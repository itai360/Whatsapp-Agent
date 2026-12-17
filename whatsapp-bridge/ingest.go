package main

// Ingestion pipeline. Based on upstream handleMessage / handleHistorySync /
// extractTextContent / extractMediaInfo / GetChatName, extended with:
//   * permission enforcement BEFORE storage (hidden / never_store chats are
//     never written; only chat metadata is kept so the owner can manage them)
//   * the private assistant channel (self-chat) routed to a separate table and
//     surfaced as events - never mixed into business data
//   * loop prevention: the agent's own messages (by persisted outbound ID and
//     by visible prefix) never produce assistant events
//   * history-sync messages are stored but never trigger the agent
//   * LID -> phone-number normalisation (upstream issue #266)
//   * captions, quoted replies, @mentions, edits and "delete for everyone"
//   * unique media naming (upstream issues #320/#370)

import (
	"context"
	"fmt"
	"mime"
	"strings"
	"time"

	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/proto/waHistorySync"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
)

// ---- content extraction (upstream functions, extended) -------------------

// extractTextContent extracts the human-readable text of a message.
// Upstream only handled Conversation and ExtendedTextMessage; captions,
// contacts, locations and polls were silently dropped.
func extractTextContent(msg *waE2E.Message) string {
	if msg == nil {
		return ""
	}
	if text := msg.GetConversation(); text != "" {
		return text
	}
	if ext := msg.GetExtendedTextMessage(); ext != nil {
		return ext.GetText()
	}
	if img := msg.GetImageMessage(); img != nil {
		return img.GetCaption()
	}
	if vid := msg.GetVideoMessage(); vid != nil {
		return vid.GetCaption()
	}
	if doc := msg.GetDocumentMessage(); doc != nil {
		return doc.GetCaption()
	}
	if c := msg.GetContactMessage(); c != nil {
		return "[contact] " + c.GetDisplayName()
	}
	if loc := msg.GetLocationMessage(); loc != nil {
		parts := []string{"[location]"}
		if loc.GetName() != "" {
			parts = append(parts, loc.GetName())
		}
		if loc.GetAddress() != "" {
			parts = append(parts, loc.GetAddress())
		}
		return strings.Join(parts, " ")
	}
	if poll := msg.GetPollCreationMessage(); poll != nil {
		return pollText(poll.GetName(), poll.GetOptions())
	}
	if poll := msg.GetPollCreationMessageV3(); poll != nil {
		return pollText(poll.GetName(), poll.GetOptions())
	}
	if br := msg.GetButtonsResponseMessage(); br != nil {
		return br.GetSelectedDisplayText()
	}
	if lr := msg.GetListResponseMessage(); lr != nil {
		return lr.GetTitle()
	}
	return ""
}

func pollText(name string, opts []*waE2E.PollCreationMessage_Option) string {
	var names []string
	for _, o := range opts {
		names = append(names, o.GetOptionName())
	}
	return "[poll] " + name + " (" + strings.Join(names, " / ") + ")"
}

type mediaFields struct {
	MediaType, Filename, MimeType, URL, DirectPath string
	MediaKey, FileSHA256, FileEncSHA256            []byte
	FileLength                                     uint64
}

func extFromMime(m, def string) string {
	if m == "" {
		return def
	}
	base := strings.TrimSpace(strings.SplitN(m, ";", 2)[0])
	switch base {
	case "image/jpeg":
		return ".jpg"
	case "audio/ogg":
		return ".ogg"
	case "video/mp4":
		return ".mp4"
	case "application/pdf":
		return ".pdf"
	}
	if exts, err := mime.ExtensionsByType(base); err == nil && len(exts) > 0 {
		return exts[0]
	}
	return def
}

// extractMediaInfo (upstream) - now also keeps direct_path and mimetype, and
// uses stable names instead of time.Now() (which collided within a second).
func extractMediaInfo(msg *waE2E.Message) mediaFields {
	if msg == nil {
		return mediaFields{}
	}
	if img := msg.GetImageMessage(); img != nil {
		return mediaFields{"image", "image" + extFromMime(img.GetMimetype(), ".jpg"), img.GetMimetype(), img.GetURL(), img.GetDirectPath(),
			img.GetMediaKey(), img.GetFileSHA256(), img.GetFileEncSHA256(), img.GetFileLength()}
	}
	if vid := msg.GetVideoMessage(); vid != nil {
		return mediaFields{"video", "video" + extFromMime(vid.GetMimetype(), ".mp4"), vid.GetMimetype(), vid.GetURL(), vid.GetDirectPath(),
			vid.GetMediaKey(), vid.GetFileSHA256(), vid.GetFileEncSHA256(), vid.GetFileLength()}
	}
	if aud := msg.GetAudioMessage(); aud != nil {
		name := "audio" + extFromMime(aud.GetMimetype(), ".ogg")
		if aud.GetPTT() {
			name = "voice" + extFromMime(aud.GetMimetype(), ".ogg")
		}
		return mediaFields{"audio", name, aud.GetMimetype(), aud.GetURL(), aud.GetDirectPath(),
			aud.GetMediaKey(), aud.GetFileSHA256(), aud.GetFileEncSHA256(), aud.GetFileLength()}
	}
	if doc := msg.GetDocumentMessage(); doc != nil {
		filename := doc.GetFileName()
		if filename == "" {
			filename = doc.GetTitle()
		}
		if filename == "" {
			filename = "document" + extFromMime(doc.GetMimetype(), "")
		}
		return mediaFields{"document", filename, doc.GetMimetype(), doc.GetURL(), doc.GetDirectPath(),
			doc.GetMediaKey(), doc.GetFileSHA256(), doc.GetFileEncSHA256(), doc.GetFileLength()}
	}
	return mediaFields{}
}

func contextInfoOf(m *waE2E.Message) *waE2E.ContextInfo {
	switch {
	case m == nil:
		return nil
	case m.GetExtendedTextMessage() != nil:
		return m.GetExtendedTextMessage().GetContextInfo()
	case m.GetImageMessage() != nil:
		return m.GetImageMessage().GetContextInfo()
	case m.GetVideoMessage() != nil:
		return m.GetVideoMessage().GetContextInfo()
	case m.GetDocumentMessage() != nil:
		return m.GetDocumentMessage().GetContextInfo()
	case m.GetAudioMessage() != nil:
		return m.GetAudioMessage().GetContextInfo()
	}
	return nil
}

// ---- identity helpers ------------------------------------------------------

func (b *Bridge) ownIDs() (pn, lid types.JID) {
	b.idMu.RLock()
	defer b.idMu.RUnlock()
	return b.ownPN, b.ownLID
}

func (b *Bridge) refreshOwnIDs() {
	if b.client == nil || b.client.Store == nil {
		return
	}
	b.idMu.Lock()
	defer b.idMu.Unlock()
	if id := b.client.Store.GetJID(); !id.IsEmpty() {
		b.ownPN = id.ToNonAD()
	}
	if lid := b.client.Store.GetLID(); !lid.IsEmpty() {
		b.ownLID = lid.ToNonAD()
	}
}

// normalizeUser maps a LID (privacy identifier) to the phone-number JID when
// the mapping is known, so one contact is not split across two chats.
func (b *Bridge) normalizeUser(ctx context.Context, jid, alt types.JID) types.JID {
	jid = jid.ToNonAD()
	if jid.Server != types.HiddenUserServer {
		return jid
	}
	if !alt.IsEmpty() && alt.Server == types.DefaultUserServer {
		return alt.ToNonAD()
	}
	if b.client != nil && b.client.Store != nil && b.client.Store.LIDs != nil {
		if pn, err := b.client.Store.LIDs.GetPNForLID(ctx, jid); err == nil && !pn.IsEmpty() {
			return pn.ToNonAD()
		}
	}
	return jid
}

func (b *Bridge) isAssistantChat(normalized, raw types.JID) bool {
	if b.cfg.assistantRole() {
		// the agent's own number: the assistant chat is the private chat with the owner
		return isNumber(normalized, b.cfg.OwnerPhone) || isNumber(raw, b.cfg.OwnerPhone)
	}
	if b.cfg.AssistantChannel != "self_chat" {
		return false
	}
	pn, lid := b.ownIDs()
	n, r := normalized.ToNonAD(), raw.ToNonAD()
	return (!pn.IsEmpty() && (n == pn || r == pn)) || (!lid.IsEmpty() && (n == lid || r == lid))
}

// isNumber: a private chat / user JID of this phone number.
func isNumber(j types.JID, phone string) bool {
	return phone != "" && j.User == phone && j.Server == types.DefaultUserServer
}

// isAgentNumberChat: on the main bridge, the owner's chat with the agent's own number. It belongs to the
// assistant bridge and is never stored or analysed here.
func (b *Bridge) isAgentNumberChat(j types.JID) bool {
	return !b.cfg.assistantRole() && isNumber(j, b.cfg.AssistantPhone)
}

func (b *Bridge) mentionsMe(ci *waE2E.ContextInfo) bool {
	if ci == nil {
		return false
	}
	pn, lid := b.ownIDs()
	for _, s := range ci.GetMentionedJID() {
		j, err := types.ParseJID(s)
		if err != nil {
			continue
		}
		j = j.ToNonAD()
		if (!pn.IsEmpty() && j.User == pn.User && j.Server == pn.Server) || (!lid.IsEmpty() && j.User == lid.User && j.Server == lid.Server) {
			return true
		}
	}
	return false
}

func looksLikeNumber(s string) bool {
	s = strings.TrimPrefix(strings.TrimSpace(s), "+")
	return s != "" && digitsOnly(s) == s
}

// historyPushName returns the name the other person set for themselves in
// WhatsApp, as carried by their own messages in a history conversation.
func historyPushName(conv *waHistorySync.Conversation) string {
	for _, hm := range conv.GetMessages() {
		m := hm.GetMessage()
		if m == nil || m.GetKey().GetFromMe() {
			continue
		}
		if pn := strings.TrimSpace(m.GetPushName()); pn != "" {
			return pn
		}
	}
	return ""
}

// chatName - upstream GetChatName without reflection, never sticking to a raw
// number when a real name becomes available.
func (b *Bridge) chatName(ctx context.Context, jid types.JID, chatJID, pushName string, fromMe bool, conv *waHistorySync.Conversation) string {
	existing := b.store.ChatName(chatJID)
	if existing != "" && !looksLikeNumber(existing) && !strings.HasPrefix(existing, "Group ") {
		return existing
	}
	name := ""
	if jid.Server == types.GroupServer {
		if conv != nil {
			if conv.GetDisplayName() != "" {
				name = conv.GetDisplayName()
			} else if conv.GetName() != "" {
				name = conv.GetName()
			}
		}
		if name == "" && b.client != nil {
			if gi, err := b.client.GetGroupInfo(ctx, jid); err == nil && gi.Name != "" {
				name = gi.Name
			}
		}
		if name == "" && existing == "" {
			name = fmt.Sprintf("Group %s", jid.User)
		}
		return name
	}
	if b.client != nil && b.client.Store != nil && b.client.Store.Contacts != nil {
		lookup := jid
		if jid.Server == types.HiddenUserServer && b.client.Store.LIDs != nil {
			// WhatsApp increasingly addresses people by a hidden id (LID); the
			// address book and push names are kept under the phone number.
			if pn, err := b.client.Store.LIDs.GetPNForLID(ctx, jid); err == nil && !pn.IsEmpty() {
				lookup = pn
			}
		}
		if c, err := b.client.Store.Contacts.GetContact(ctx, lookup); err == nil {
			switch {
			case c.FullName != "":
				name = c.FullName
			case c.FirstName != "":
				name = c.FirstName
			case c.BusinessName != "":
				name = c.BusinessName
			case c.PushName != "":
				name = c.PushName
			}
		}
	}
	if name == "" && conv != nil && conv.GetName() != "" {
		name = conv.GetName()
	}
	if name == "" && !fromMe && pushName != "" {
		name = pushName
	}
	if name == "" && existing == "" {
		name = "+" + jid.User
	}
	return name
}

// ---- main ingestion path ---------------------------------------------------

type ingestResult string

const (
	resultStored      ingestResult = "stored"
	resultAssistant   ingestResult = "assistant"
	resultAgentEcho   ingestResult = "agent_echo"
	resultBlocked     ingestResult = "blocked_by_policy"
	resultSkipped     ingestResult = "skipped"
	resultChanged     ingestResult = "changed"
	resultDuplicate   ingestResult = "duplicate"
	resultStoreFailed ingestResult = "store_failed"
)

// processMessage handles live messages and history-sync messages alike.
func (b *Bridge) processMessage(ctx context.Context, evt *events.Message, source string) ingestResult {
	info := evt.Info
	if info.Chat.Server == types.BroadcastServer || info.Chat.Server == types.NewsletterServer || info.Chat.User == "status" {
		return resultSkipped
	}
	if evt.Message == nil || evt.Message.GetReactionMessage() != nil || evt.Message.GetStickerMessage() != nil {
		return resultSkipped
	}
	chat := info.Chat.ToNonAD()
	if !info.IsGroup {
		alt := info.SenderAlt
		if info.IsFromMe {
			alt = info.RecipientAlt
		}
		chat = b.normalizeUser(ctx, chat, alt)
	}
	chatJID := chat.String()
	sender := b.normalizeUser(ctx, info.Sender, info.SenderAlt)

	if b.cfg.assistantRole() && (info.IsGroup || !b.isAssistantChat(chat, info.Chat)) {
		return resultSkipped // the agent's number reads nobody but the owner, and keeps nothing else
	}
	if b.isAgentNumberChat(chat) {
		return resultSkipped
	}
	if pm := evt.Message.GetProtocolMessage(); pm != nil {
		return b.handleProtocol(ctx, chat, chatJID, pm, info.Timestamp)
	}

	content := extractTextContent(evt.Message)
	media := extractMediaInfo(evt.Message)
	ci := contextInfoOf(evt.Message)
	senderName := info.PushName
	if info.IsFromMe {
		senderName = "me"
	}
	sm := StoredMessage{
		ID: info.ID, ChatJID: chatJID, Sender: sender.User, SenderJID: sender.String(), SenderName: senderName,
		Content: content, Timestamp: info.Timestamp, IsFromMe: info.IsFromMe,
		MediaType: media.MediaType, Filename: media.Filename, MimeType: media.MimeType, URL: media.URL,
		DirectPath: media.DirectPath, MediaKey: media.MediaKey, FileSHA256: media.FileSHA256,
		FileEncSHA256: media.FileEncSHA256, FileLength: media.FileLength,
		QuotedID: ci.GetStanzaID(), MentionsMe: b.mentionsMe(ci), Source: source,
	}

	if b.isAssistantChat(chat, info.Chat) {
		return b.handleAssistantMessage(&sm)
	}

	policy := b.policies.Get(chatJID)
	name := b.chatName(ctx, chat, chatJID, info.PushName, info.IsFromMe, nil)
	if err := b.store.StoreChat(chatJID, name, info.Timestamp, info.IsGroup); err != nil {
		b.log.Warnf("Failed to store chat: %v", err)
	}
	if !PolicyAllowsStore(policy) {
		// Hidden / never_store / undecided: the content is dropped here and
		// never reaches disk, indexes, transcription or the AI provider.
		return resultBlocked
	}
	if content == "" && media.MediaType == "" {
		return resultSkipped
	}
	if err := b.store.StoreMessage(&sm); err != nil {
		b.log.Warnf("Failed to store message: %v", err)
		return resultStoreFailed
	}
	if source == "live" {
		_ = b.store.AddEvent("message_stored", chatJID, info.ID, info.Timestamp, map[string]any{
			"is_from_me": info.IsFromMe, "media_type": media.MediaType, "mentions_me": sm.MentionsMe,
		})
	}
	return resultStored
}

func (b *Bridge) handleAssistantMessage(sm *StoredMessage) ingestResult {
	fromAgent := b.store.IsOwnOutbound(sm.ID) ||
		(b.cfg.AgentPrefix != "" && strings.HasPrefix(strings.TrimSpace(sm.Content), b.cfg.AgentPrefix))
	// self chat: the owner writes from her own account (IsFromMe). Agent's number: she is the other side, and
	// anything sent from the agent's account itself is never a command.
	ownerWrote := sm.IsFromMe
	if b.cfg.assistantRole() {
		fromAgent = fromAgent || sm.IsFromMe
		ownerWrote = !sm.IsFromMe
	}
	am := &AssistantMessage{StoredMessage: *sm, FromAgent: fromAgent}
	inserted, err := b.store.StoreAssistantMessage(am)
	if err != nil {
		b.log.Warnf("Failed to store assistant message: %v", err)
		return resultStoreFailed
	}
	if !inserted {
		return resultDuplicate // redelivery must not trigger the agent twice
	}
	if fromAgent {
		return resultAgentEcho
	}
	// Only live messages written by the owner can command the agent.
	// History sync and anything not from the owner never trigger it.
	if sm.Source != "live" || !ownerWrote {
		return resultAssistant
	}
	_ = b.store.AddEvent("assistant_message", sm.ChatJID, sm.ID, sm.Timestamp, map[string]any{
		"text": sm.Content, "media_type": sm.MediaType, "mime_type": sm.MimeType,
		"filename": sm.Filename, "quoted_id": sm.QuotedID,
	})
	return resultAssistant
}

func (b *Bridge) handleProtocol(ctx context.Context, chat types.JID, chatJID string, pm *waE2E.ProtocolMessage, ts time.Time) ingestResult {
	targetID := pm.GetKey().GetID()
	if targetID == "" || b.isAssistantChat(chat, chat) {
		return resultSkipped
	}
	switch pm.GetType() {
	case waE2E.ProtocolMessage_REVOKE:
		if changed, _ := b.store.ApplyRevoke(chatJID, targetID); changed {
			_ = b.store.AddEvent("message_changed", chatJID, targetID, ts, map[string]any{"change": "deleted"})
			return resultChanged
		}
	case waE2E.ProtocolMessage_MESSAGE_EDIT:
		if !PolicyAllowsStore(b.policies.Get(chatJID)) {
			return resultBlocked
		}
		newText := extractTextContent(pm.GetEditedMessage())
		if changed, _ := b.store.ApplyEdit(chatJID, targetID, newText, ts); changed {
			_ = b.store.AddEvent("message_changed", chatJID, targetID, ts, map[string]any{"change": "edited"})
			return resultChanged
		}
	}
	return resultSkipped
}

// handleHistorySync - upstream logic, now routed through processMessage via
// whatsmeow's ParseWebMessage so history and live messages share one policy
// path. History messages are tagged source=history and never wake the agent.
func (b *Bridge) handleHistorySync(ctx context.Context, hs *events.HistorySync) {
	if b.cfg.assistantRole() {
		return // old messages never command the agent, and the agent's number keeps no history
	}
	convs := hs.Data.GetConversations()
	stored, blocked := 0, 0
	for _, conv := range convs {
		jid, err := types.ParseJID(conv.GetID())
		if err != nil {
			continue
		}
		// Refresh the chat name from the richer history metadata.
		if jid.Server == types.GroupServer || jid.Server == types.DefaultUserServer || jid.Server == types.HiddenUserServer {
			norm := jid.ToNonAD()
			if !b.isAssistantChat(norm, norm) && !b.isAgentNumberChat(norm) {
				if name := b.chatName(ctx, norm, norm.String(), historyPushName(conv), false, conv); name != "" {
					var latest time.Time
					if msgs := conv.GetMessages(); len(msgs) > 0 {
						latest = time.Unix(int64(msgs[0].GetMessage().GetMessageTimestamp()), 0)
					}
					_ = b.store.StoreChat(norm.String(), name, latest, jid.Server == types.GroupServer)
				}
			}
		}
		for _, hm := range conv.GetMessages() {
			if hm.GetMessage() == nil || b.client == nil {
				continue
			}
			evt, err := b.client.ParseWebMessage(jid, hm.GetMessage())
			if err != nil {
				continue
			}
			switch b.processMessage(ctx, evt, "history") {
			case resultStored:
				stored++
			case resultBlocked:
				blocked++
			}
		}
	}
	b.store.SetKV("history_sync_last_at", fmt.Sprint(time.Now().Unix()))
	b.store.SetKV("history_sync_progress", fmt.Sprint(hs.Data.GetProgress()))
	b.store.SetKV("history_sync_type", hs.Data.GetSyncType().String())
	_ = b.store.AddEvent("history_sync", "", "", time.Now(), map[string]any{
		"conversations": len(convs), "stored": stored, "blocked_by_policy": blocked, "progress": hs.Data.GetProgress(),
	})
	b.log.Infof("History sync: %d conversations, %d messages stored, %d dropped by policy", len(convs), stored, blocked)
}
