package main

// REST API. Upstream exposed /api/send and /api/download on ":8080" (all
// interfaces) with no authentication, and /api/send accepted any recipient,
// any text and any local file path. This version:
//   * binds 127.0.0.1 by default and requires a bearer token on /api/*
//   * only sends to the owner's own assistant chat freely; any other recipient
//     needs a signed, unexpired, single-use owner approval AND a read_send
//     chat policy (see approval.go)
//   * no longer accepts arbitrary file paths - media is referenced by message
//   * checks the chat policy before serving media
//   * pre-records outgoing message IDs (loop prevention across restarts) and
//     reports uncertain delivery as "unknown", never as "sent"
//   * rate limits, an emergency kill switch, status and health endpoints

import (
	"bytes"
	"context"
	"crypto/subtle"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/types"
	waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"
)

type Bridge struct {
	cfg      *Config
	client   *whatsmeow.Client
	store    *MessageStore
	policies *PolicyCache
	vault    *SessionVault
	log      waLog.Logger

	idMu   sync.RWMutex
	ownPN  types.JID
	ownLID types.JID

	assistantLimiter *rateLimiter
	approvedLimiter  *rateLimiter
	killed           atomic.Bool
	sendMu           sync.Mutex
	reconnect        func() error
}

func NewBridge(cfg *Config, client *whatsmeow.Client, store *MessageStore, policies *PolicyCache, vault *SessionVault, log waLog.Logger) *Bridge {
	b := &Bridge{
		cfg: cfg, client: client, store: store, policies: policies, vault: vault, log: log,
		assistantLimiter: newRateLimiter(cfg.AssistantSendPerMin, time.Minute),
		approvedLimiter:  newRateLimiter(cfg.ApprovedSendPerHour, time.Hour),
	}
	if b.killSwitchFile() != "" {
		if _, err := os.Stat(b.killSwitchFile()); err == nil {
			b.killed.Store(true)
		}
	}
	if store.GetKV("kill_switch") == "engaged" {
		b.killed.Store(true)
	}
	return b
}

func (b *Bridge) killSwitchFile() string { return filepath.Join(b.cfg.StoreDir, "KILL_SWITCH") }

// ---- HTTP plumbing -----------------------------------------------------------

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func (b *Bridge) auth(next http.HandlerFunc) http.HandlerFunc {
	return b.authLimit(next, 1<<20)
}

func (b *Bridge) authLimit(next http.HandlerFunc, maxBody int64) http.HandlerFunc {
	expected := []byte("Bearer " + b.cfg.APIToken)
	return func(w http.ResponseWriter, r *http.Request) {
		got := []byte(r.Header.Get("Authorization"))
		if subtle.ConstantTimeCompare(got, expected) != 1 {
			writeJSON(w, http.StatusUnauthorized, map[string]any{"success": false, "message": "unauthorized"})
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, maxBody)
		next(w, r)
	}
}

// mainOnly: endpoints that make no sense on the agent's own number (it reads nobody but the owner).
func (b *Bridge) mainOnly(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if b.cfg.assistantRole() {
			writeJSON(w, http.StatusForbidden, map[string]any{"success": false, "message": "not available on the assistant number"})
			return
		}
		next(w, r)
	}
}

func decode(r *http.Request, v any) error {
	dec := json.NewDecoder(r.Body)
	dec.DisallowUnknownFields()
	return dec.Decode(v)
}

func (b *Bridge) Routes() *http.ServeMux {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", b.handleHealth)
	mux.HandleFunc("GET /api/status", b.auth(b.handleStatus))
	sendLimit := int64(1 << 20)
	if b.cfg.assistantRole() {
		// files for the owner travel inline (base64) to the agent's number
		sendLimit = min(b.cfg.MaxMediaBytes, 32<<20)*4/3 + 64<<10
	}
	mux.HandleFunc("POST /api/send", b.authLimit(b.handleSend, sendLimit))
	mux.HandleFunc("POST /api/download", b.auth(b.handleDownload))
	mux.HandleFunc("GET /api/events", b.auth(b.handleEvents))
	mux.HandleFunc("POST /api/policy/reload", b.auth(b.handlePolicyReload))
	mux.HandleFunc("GET /api/groups/members", b.auth(b.mainOnly(b.handleGroupMembers)))
	mux.HandleFunc("POST /api/revoke", b.auth(b.handleRevoke))
	mux.HandleFunc("POST /api/kill", b.auth(b.handleKill))
	mux.HandleFunc("POST /api/resume", b.auth(b.handleResume))
	mux.HandleFunc("POST /api/directory/sync", b.auth(b.mainOnly(b.handleDirectorySync)))
	mux.HandleFunc("POST /api/relink", b.auth(b.handleRelink))
	return mux
}

// ---- health / status ---------------------------------------------------------

func (b *Bridge) connected() bool { return b.client != nil && b.client.IsConnected() }

func (b *Bridge) handleHealth(w http.ResponseWriter, r *http.Request) {
	// Minimal, unauthenticated: process liveness only (used by Docker).
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (b *Bridge) handleStatus(w http.ResponseWriter, r *http.Request) {
	pn, lid := b.ownIDs()
	loggedIn := b.client != nil && b.client.Store != nil && b.client.Store.ID != nil
	writeJSON(w, http.StatusOK, map[string]any{
		"connected":             b.connected(),
		"logged_in":             loggedIn,
		"own_jid":               pn.String(),
		"own_lid":               lid.String(),
		"assistant_channel":     b.cfg.AssistantChannel,
		"bridge_role":           b.cfg.BridgeRole,
		"kill_switch":           b.killed.Load(),
		"connection_state":      b.store.GetKV("connection_state"),
		"last_connected_at":     b.store.GetKV("last_connected_at"),
		"last_disconnected_at":  b.store.GetKV("last_disconnected_at"),
		"history_sync_last_at":  b.store.GetKV("history_sync_last_at"),
		"history_sync_progress": b.store.GetKV("history_sync_progress"),
		"offline_sync_done_at":  b.store.GetKV("offline_sync_completed_at"),
		"session_encrypted":     b.vault != nil,
		"account_role":          b.cfg.AccountRole,
	})
}

// ---- send ----------------------------------------------------------------------

type SendRequest struct {
	Recipient string    `json:"recipient"`
	Message   string    `json:"message"`
	MediaPath string    `json:"media_path,omitempty"` // upstream field: rejected
	Media     *MediaRef `json:"media,omitempty"`
	Kind      string    `json:"kind"` // assistant | approved
	Approval  *Approval `json:"approval,omitempty"`
	// Attachment is a small file generated by the agent (a calendar .ics).
	// Accepted only for kind=assistant (the owner's own chat), only text/calendar.
	Attachment *InlineFile `json:"attachment,omitempty"`
}

type InlineFile struct {
	Filename string `json:"filename"`
	MimeType string `json:"mime_type"`
	Data     string `json:"data"` // base64
}

const maxInlineFileBytes = 64 * 1024

var inlineFileName = regexp.MustCompile(`^[A-Za-z0-9._-]{1,60}\.ics$`)

// decodeInlineFile validates an agent-generated attachment: calendar files only,
// small, with a plain file name (no paths).
func decodeInlineFile(f *InlineFile) ([]byte, error) {
	if f.MimeType != "text/calendar" {
		return nil, errors.New("only text/calendar attachments are accepted")
	}
	if !inlineFileName.MatchString(f.Filename) {
		return nil, errors.New("attachment file name must be a plain name ending in .ics")
	}
	if base64.StdEncoding.DecodedLen(len(f.Data)) > maxInlineFileBytes+3 {
		return nil, errors.New("attachment too large")
	}
	data, err := base64.StdEncoding.DecodeString(f.Data)
	if err != nil {
		return nil, errors.New("attachment is not valid base64")
	}
	if len(data) == 0 || len(data) > maxInlineFileBytes {
		return nil, errors.New("attachment size out of range")
	}
	if !bytes.HasPrefix(data, []byte("BEGIN:VCALENDAR")) {
		return nil, errors.New("attachment is not a calendar file")
	}
	return data, nil
}

var ownerFileName = regexp.MustCompile(`^[^/\\\x00-\x1f]{1,120}$`)

// decodeOwnerFile: on the agent's own number, a file for the owner (a document or a picture she asked to see)
// travels inline. Plain file name, size cap; it can only ever go to the owner.
func (b *Bridge) decodeOwnerFile(f *InlineFile) ([]byte, error) {
	if !ownerFileName.MatchString(f.Filename) || strings.Contains(f.Filename, "..") {
		return nil, errors.New("attachment file name must be a plain name")
	}
	if f.MimeType == "" || len(f.MimeType) > 100 {
		return nil, errors.New("attachment mime type is required")
	}
	limit := min(b.cfg.MaxMediaBytes, 32<<20)
	if int64(base64.StdEncoding.DecodedLen(len(f.Data))) > limit+3 {
		return nil, errors.New("attachment too large")
	}
	data, err := base64.StdEncoding.DecodeString(f.Data)
	if err != nil {
		return nil, errors.New("attachment is not valid base64")
	}
	if len(data) == 0 || int64(len(data)) > limit {
		return nil, errors.New("attachment size out of range")
	}
	return data, nil
}

type SendResponse struct {
	Success   bool   `json:"success"`
	Message   string `json:"message"`
	MessageID string `json:"message_id,omitempty"`
	Timestamp int64  `json:"timestamp,omitempty"`
	Status    string `json:"status"` // sent | failed | unknown | rejected
}

func reject(w http.ResponseWriter, code int, msg string) {
	writeJSON(w, code, SendResponse{Success: false, Message: msg, Status: "rejected"})
}

func (b *Bridge) handleSend(w http.ResponseWriter, r *http.Request) {
	var req SendRequest
	if err := decode(r, &req); err != nil {
		reject(w, http.StatusBadRequest, "invalid request format")
		return
	}
	if b.killed.Load() {
		reject(w, http.StatusLocked, "kill switch engaged: all sending is disabled")
		return
	}
	if req.MediaPath != "" {
		reject(w, http.StatusBadRequest, "media_path is disabled for security (arbitrary file read, upstream issue #241); reference media by message instead")
		return
	}
	if req.Attachment != nil && (req.Kind != "assistant" || req.Media != nil) {
		reject(w, http.StatusForbidden, "attachments are only accepted for kind=assistant, without media")
		return
	}
	if b.cfg.assistantRole() && (req.Kind != "assistant" || req.Media != nil) {
		reject(w, http.StatusForbidden, "the assistant number only sends to the owner (kind=assistant), never media of other chats")
		return
	}
	if strings.TrimSpace(req.Message) == "" && req.Media == nil && req.Attachment == nil {
		reject(w, http.StatusBadRequest, "message or media is required")
		return
	}
	if len(req.Message) > 8000 {
		reject(w, http.StatusBadRequest, "message too long")
		return
	}
	var to types.JID
	var approvalID string
	text := req.Message
	switch req.Kind {
	case "assistant":
		var owner types.JID
		if b.cfg.assistantRole() {
			owner = types.NewJID(b.cfg.OwnerPhone, types.DefaultUserServer) // the agent's number writes to her
		} else {
			if b.cfg.AssistantChannel != "self_chat" {
				reject(w, http.StatusForbidden, "assistant channel is not the self-chat on this bridge")
				return
			}
			if owner, _ = b.ownIDs(); owner.IsEmpty() {
				reject(w, http.StatusServiceUnavailable, "own JID unknown (not logged in)")
				return
			}
		}
		if req.Recipient != "" && req.Recipient != "assistant" && req.Recipient != owner.String() {
			reject(w, http.StatusForbidden, "kind=assistant can only send to the owner")
			return
		}
		if !b.assistantLimiter.Allow() {
			reject(w, http.StatusTooManyRequests, "assistant send rate limit exceeded")
			return
		}
		to = owner
		if b.cfg.AgentPrefix != "" && text != "" && !strings.HasPrefix(text, b.cfg.AgentPrefix) {
			text = b.cfg.AgentPrefix + " " + text
		}
	case "approved":
		jid, err := types.ParseJID(req.Recipient)
		if err != nil || !strings.Contains(req.Recipient, "@") {
			reject(w, http.StatusBadRequest, "recipient must be a full JID")
			return
		}
		if jid.Server == types.BroadcastServer || jid.Server == types.NewsletterServer {
			reject(w, http.StatusForbidden, "broadcast/newsletter sends are not allowed")
			return
		}
		if err := verifyApproval(b.cfg.ApprovalKey, req.Approval, req.Recipient, req.Message, req.Media, time.Now()); err != nil {
			reject(w, http.StatusForbidden, err.Error())
			return
		}
		if p := b.policies.Get(req.Recipient); p != PolicyReadSend {
			reject(w, http.StatusForbidden, fmt.Sprintf("chat policy is %s; sending requires read_send", p))
			return
		}
		if !b.approvedLimiter.Allow() {
			reject(w, http.StatusTooManyRequests, "approved send rate limit exceeded")
			return
		}
		to = jid
		approvalID = req.Approval.ID
	default:
		reject(w, http.StatusBadRequest, "kind must be assistant or approved")
		return
	}

	var fileData []byte
	if req.Attachment != nil {
		decodeFile := decodeInlineFile
		if b.cfg.assistantRole() {
			decodeFile = b.decodeOwnerFile
		}
		var err error
		if fileData, err = decodeFile(req.Attachment); err != nil {
			reject(w, http.StatusBadRequest, err.Error())
			return
		}
	}
	if !b.connected() {
		reject(w, http.StatusServiceUnavailable, "not connected to WhatsApp")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 120*time.Second)
	defer cancel()

	var msg *waE2E.Message
	if req.Media != nil {
		if !PolicyAllowsStore(b.policies.Get(req.Media.ChatJID)) {
			reject(w, http.StatusForbidden, "source chat of the media is not readable under the current policy")
			return
		}
		res, err := b.downloadMedia(ctx, req.Media.MessageID, req.Media.ChatJID, false)
		if err != nil {
			reject(w, http.StatusBadRequest, "media unavailable: "+err.Error())
			return
		}
		data, err := os.ReadFile(res.AbsPath)
		if err != nil {
			reject(w, http.StatusInternalServerError, "media unreadable")
			return
		}
		if msg, err = b.buildMediaMessage(ctx, data, res.Filename, res.MimeType, text); err != nil {
			writeJSON(w, http.StatusBadGateway, SendResponse{Success: false, Message: err.Error(), Status: "failed"})
			return
		}
	} else if req.Attachment != nil {
		var err error
		if msg, err = b.buildMediaMessage(ctx, fileData, req.Attachment.Filename, req.Attachment.MimeType, text); err != nil {
			writeJSON(w, http.StatusBadGateway, SendResponse{Success: false, Message: err.Error(), Status: "failed"})
			return
		}
	} else {
		msg = &waE2E.Message{Conversation: proto.String(text)}
	}

	b.sendMu.Lock()
	defer b.sendMu.Unlock()
	id := b.client.GenerateMessageID()
	if err := b.store.ReserveOutbound(id, to.String(), req.Kind, approvalID, contentSHA256(req.Message)); err != nil {
		if errors.Is(err, ErrApprovalReused) {
			reject(w, http.StatusConflict, "this approval was already used - duplicate send prevented")
			return
		}
		reject(w, http.StatusInternalServerError, "could not record outbound message")
		return
	}
	resp, err := b.client.SendMessage(ctx, to, msg, whatsmeow.SendRequestExtra{ID: id})
	if err != nil {
		status := "failed"
		if errors.Is(err, context.DeadlineExceeded) || errors.Is(err, whatsmeow.ErrMessageTimedOut) {
			status = "unknown" // may or may not have been delivered: never claim success
		}
		b.store.FinishOutbound(id, status, time.Time{}, err.Error())
		writeJSON(w, http.StatusBadGateway, SendResponse{Success: false, Message: "error sending message: " + err.Error(), MessageID: id, Status: status})
		return
	}
	b.store.FinishOutbound(id, "sent", resp.Timestamp, "")
	writeJSON(w, http.StatusOK, SendResponse{Success: true, Message: "sent", MessageID: id, Timestamp: resp.Timestamp.Unix(), Status: "sent"})
}

// ---- download --------------------------------------------------------------------

type DownloadMediaRequest struct {
	MessageID string `json:"message_id"`
	ChatJID   string `json:"chat_jid"`
	Assistant bool   `json:"assistant,omitempty"`
}

func (b *Bridge) handleDownload(w http.ResponseWriter, r *http.Request) {
	var req DownloadMediaRequest
	if err := decode(r, &req); err != nil || req.MessageID == "" || req.ChatJID == "" {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "message": "message_id and chat_jid are required"})
		return
	}
	if req.Assistant {
		if jid, err := types.ParseJID(req.ChatJID); err != nil || !b.isAssistantChat(jid, jid) {
			writeJSON(w, http.StatusForbidden, map[string]any{"success": false, "message": "not the assistant chat"})
			return
		}
	} else if !PolicyAllowsStore(b.policies.Get(req.ChatJID)) {
		writeJSON(w, http.StatusForbidden, map[string]any{"success": false, "message": "chat is not readable under the current policy"})
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 120*time.Second)
	defer cancel()
	res, err := b.downloadMedia(ctx, req.MessageID, req.ChatJID, req.Assistant)
	if err != nil {
		writeJSON(w, http.StatusBadGateway, map[string]any{"success": false, "message": "Failed to download media: " + err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"success": true, "message": "Successfully downloaded " + res.MediaType + " media",
		"filename": res.Filename, "path": res.AbsPath, "relative_path": res.RelPath,
		"media_type": res.MediaType, "mime_type": res.MimeType, "size": res.Size,
	})
}

// ---- events -----------------------------------------------------------------------

// handleEvents lets the agent poll this bridge's outbox (the assistant bridge keeps its own database).
func (b *Bridge) handleEvents(w http.ResponseWriter, r *http.Request) {
	after, err := strconv.ParseInt(r.URL.Query().Get("after"), 10, 64)
	if err != nil {
		after = 0
	}
	limit, err := strconv.Atoi(r.URL.Query().Get("limit"))
	if err != nil || limit <= 0 || limit > 200 {
		limit = 100
	}
	evs, last, err := b.store.ListEvents(after, limit)
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"success": false, "message": "events unavailable"})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"success": true, "events": evs, "last_seq": last})
}

// ---- policy / groups / revoke ------------------------------------------------------

func (b *Bridge) handlePolicyReload(w http.ResponseWriter, r *http.Request) {
	if err := b.policies.Reload(); err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"success": false, "message": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"success": true})
}

func (b *Bridge) handleGroupMembers(w http.ResponseWriter, r *http.Request) {
	raw := r.URL.Query().Get("jid")
	jid, err := types.ParseJID(raw)
	if err != nil || jid.Server != types.GroupServer {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "message": "jid must be a group JID"})
		return
	}
	if !PolicyAllowsStore(b.policies.Get(jid.String())) {
		writeJSON(w, http.StatusForbidden, map[string]any{"success": false, "message": "group is not readable under the current policy"})
		return
	}
	if !b.connected() {
		writeJSON(w, http.StatusServiceUnavailable, map[string]any{"success": false, "message": "not connected"})
		return
	}
	gi, err := b.client.GetGroupInfo(r.Context(), jid)
	if err != nil {
		writeJSON(w, http.StatusBadGateway, map[string]any{"success": false, "message": err.Error()})
		return
	}
	var members []map[string]any
	for _, p := range gi.Participants {
		pj := b.normalizeUser(r.Context(), p.JID, p.PhoneNumber)
		name := ""
		if c, err := b.client.Store.Contacts.GetContact(r.Context(), pj); err == nil {
			name = c.FullName
			if name == "" {
				name = c.PushName
			}
		}
		members = append(members, map[string]any{"jid": pj.String(), "name": name, "is_admin": p.IsAdmin || p.IsSuperAdmin})
	}
	writeJSON(w, http.StatusOK, map[string]any{"success": true, "name": gi.Name, "topic": gi.Topic, "members": members})
}

func (b *Bridge) handleRevoke(w http.ResponseWriter, r *http.Request) {
	var req struct {
		MessageID string `json:"message_id"`
	}
	if err := decode(r, &req); err != nil || req.MessageID == "" {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false})
		return
	}
	pn, _ := b.ownIDs()
	if b.cfg.AssistantChannel != "self_chat" || pn.IsEmpty() || !b.connected() {
		writeJSON(w, http.StatusForbidden, map[string]any{"success": false, "message": "revoke only works in the self-chat assistant channel"})
		return
	}
	// Only messages in the owner's own chat can be revoked (e.g. a PIN the owner typed).
	var n int
	_ = b.store.db.QueryRow(`SELECT COUNT(1) FROM assistant_messages WHERE id = ? AND is_from_me = 1`, req.MessageID).Scan(&n)
	if n == 0 {
		writeJSON(w, http.StatusNotFound, map[string]any{"success": false, "message": "unknown assistant message"})
		return
	}
	if _, err := b.client.SendMessage(r.Context(), pn, b.client.BuildRevoke(pn, types.EmptyJID, req.MessageID)); err != nil {
		writeJSON(w, http.StatusBadGateway, map[string]any{"success": false, "message": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"success": true})
}

// ---- emergency kill switch ---------------------------------------------------------

func (b *Bridge) engageKill(reason string) {
	b.killed.Store(true)
	b.store.SetKV("kill_switch", "engaged")
	b.store.SetKV("kill_switch_reason", reason)
	_ = os.WriteFile(b.killSwitchFile(), []byte(reason+"\n"), 0o600)
	_ = b.store.AddEvent("connection", "", "", time.Now(), map[string]any{"state": "killed", "reason": reason})
}

func (b *Bridge) handleKill(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Logout bool   `json:"logout"`
		Reason string `json:"reason"`
	}
	_ = decode(r, &req)
	if req.Reason == "" {
		req.Reason = "manual"
	}
	b.engageKill(req.Reason)
	if b.client != nil {
		if req.Logout && b.client.Store != nil && b.client.Store.ID != nil {
			ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
			_ = b.client.Logout(ctx)
			cancel()
			if b.vault != nil {
				b.vault.Destroy()
			}
		}
		b.client.Disconnect()
	}
	b.store.SetKV("connection_state", "killed")
	b.log.Warnf("KILL SWITCH ENGAGED (%s), logout=%v", req.Reason, req.Logout)
	writeJSON(w, http.StatusOK, map[string]any{"success": true, "logged_out": req.Logout})
}

func (b *Bridge) handleResume(w http.ResponseWriter, r *http.Request) {
	b.killed.Store(false)
	b.store.SetKV("kill_switch", "")
	_ = os.Remove(b.killSwitchFile())
	if b.reconnect != nil && !b.connected() {
		if err := b.reconnect(); err != nil {
			writeJSON(w, http.StatusBadGateway, map[string]any{"success": false, "message": err.Error()})
			return
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"success": true})
}
