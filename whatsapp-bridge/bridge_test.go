package main

import (
	"bytes"
	"database/sql"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"go.mau.fi/whatsmeow/proto/waCommon"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"
)

const testToken = "test-token-0123456789abcdef0123"

var (
	ownJID      = types.NewJID("972500000001", types.DefaultUserServer)
	clientJID   = types.NewJID("972500000002", types.DefaultUserServer)
	familyGroup = types.NewJID("120363000000000001", types.GroupServer)
)

func newTestBridge(t *testing.T) *Bridge {
	t.Helper()
	dir := t.TempDir()
	store, err := NewMessageStore(dir)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { store.Close() })
	cfg := &Config{
		StoreDir: dir, MediaDir: filepath.Join(dir, "media"), APIToken: testToken,
		ApprovalKey: bytes.Repeat([]byte{7}, 32), AssistantChannel: "self_chat", AgentPrefix: "🤖",
		DefaultPolicy: PolicyHidden, AssistantSendPerMin: 100, ApprovedSendPerHour: 100, MaxMediaBytes: 1 << 20,
	}
	b := NewBridge(cfg, nil, store, NewPolicyCache(store, PolicyHidden), nil, waLog.Noop)
	b.ownPN = ownJID
	return b
}

func textEvent(chat, sender types.JID, id, text string, fromMe bool, ts time.Time) *events.Message {
	return &events.Message{
		Info: types.MessageInfo{
			MessageSource: types.MessageSource{Chat: chat, Sender: sender, IsFromMe: fromMe, IsGroup: chat.Server == types.GroupServer},
			ID:            id, Timestamp: ts, PushName: "Noa",
		},
		Message: &waE2E.Message{Conversation: proto.String(text)},
	}
}

func count(t *testing.T, b *Bridge, q string, args ...any) int {
	t.Helper()
	var n int
	if err := b.store.db.QueryRow(q, args...).Scan(&n); err != nil {
		t.Fatal(err)
	}
	return n
}

func TestNewChatsAreHiddenByDefault(t *testing.T) {
	b := newTestBridge(t)
	res := b.processMessage(t.Context(), textEvent(clientJID, clientJID, "M1", "secret content", false, time.Now()), "live")
	if res != resultBlocked {
		t.Fatalf("expected blocked, got %s", res)
	}
	if n := count(t, b, `SELECT COUNT(*) FROM messages`); n != 0 {
		t.Fatalf("hidden chat content was stored (%d rows)", n)
	}
	// metadata is kept so the owner can decide
	if n := count(t, b, `SELECT COUNT(*) FROM chats WHERE jid = ?`, clientJID.String()); n != 1 {
		t.Fatalf("chat metadata missing")
	}
	if n := count(t, b, `SELECT COUNT(*) FROM events WHERE kind = 'message_stored'`); n != 0 {
		t.Fatalf("event emitted for hidden chat")
	}
}

func TestReadOnlyChatIsStoredAndNeverStoreIsNot(t *testing.T) {
	b := newTestBridge(t)
	b.policies.Set(clientJID.String(), PolicyReadOnly)
	b.policies.Set(familyGroup.String(), PolicyNeverStore)
	if r := b.processMessage(t.Context(), textEvent(clientJID, clientJID, "M1", "can you send the quote?", false, time.Now()), "live"); r != resultStored {
		t.Fatalf("expected stored, got %s", r)
	}
	if r := b.processMessage(t.Context(), textEvent(familyGroup, clientJID, "M2", "family stuff", false, time.Now()), "live"); r != resultBlocked {
		t.Fatalf("never_store chat must be blocked, got %s", r)
	}
	if n := count(t, b, `SELECT COUNT(*) FROM messages WHERE content LIKE '%family%'`); n != 0 {
		t.Fatal("never_store content leaked to disk")
	}
	if n := count(t, b, `SELECT COUNT(*) FROM events WHERE kind = 'message_stored' AND chat_jid = ?`, clientJID.String()); n != 1 {
		t.Fatal("expected message_stored event for live message")
	}
	// history messages are stored but produce no live event
	b.processMessage(t.Context(), textEvent(clientJID, clientJID, "M3", "old message", false, time.Now().Add(-48*time.Hour)), "history")
	if n := count(t, b, `SELECT COUNT(*) FROM events WHERE ref_id = 'M3'`); n != 0 {
		t.Fatal("history message produced an event")
	}
}

func TestAssistantChannelRoutingAndLoopPrevention(t *testing.T) {
	b := newTestBridge(t)
	now := time.Now()
	// Owner writes to self chat -> exactly one assistant event, not stored as business data.
	r := b.processMessage(t.Context(), textEvent(ownJID, ownJID, "A1", "דשבורד", true, now), "live")
	if r != resultAssistant {
		t.Fatalf("expected assistant, got %s", r)
	}
	if n := count(t, b, `SELECT COUNT(*) FROM events WHERE kind='assistant_message' AND ref_id='A1'`); n != 1 {
		t.Fatal("assistant event missing")
	}
	if n := count(t, b, `SELECT COUNT(*) FROM messages`); n != 0 {
		t.Fatal("assistant chat leaked into business messages table")
	}
	// Redelivery of the same message must not trigger twice.
	if r := b.processMessage(t.Context(), textEvent(ownJID, ownJID, "A1", "דשבורד", true, now), "live"); r != resultDuplicate {
		t.Fatalf("expected duplicate, got %s", r)
	}
	// The echo of a message the agent sent (ID reserved before sending) is ignored,
	// even after a restart because the reservation is persisted.
	if err := b.store.ReserveOutbound("AGENT1", ownJID.String(), "assistant", "", "x"); err != nil {
		t.Fatal(err)
	}
	if r := b.processMessage(t.Context(), textEvent(ownJID, ownJID, "AGENT1", "מרכז השליטה שלך", true, now), "live"); r != resultAgentEcho {
		t.Fatalf("expected agent echo, got %s", r)
	}
	// Prefix guard catches agent messages even without a reservation.
	if r := b.processMessage(t.Context(), textEvent(ownJID, ownJID, "AGENT2", "🤖 בוקר טוב", true, now), "live"); r != resultAgentEcho {
		t.Fatalf("expected prefix echo, got %s", r)
	}
	// History sync of the self chat never triggers the agent.
	b.processMessage(t.Context(), textEvent(ownJID, ownJID, "H1", "old command", true, now.Add(-time.Hour)), "history")
	if n := count(t, b, `SELECT COUNT(*) FROM events WHERE kind='assistant_message'`); n != 1 {
		t.Fatalf("expected exactly one assistant event, got %d", n)
	}
}

func TestOwnLIDSelfChatIsAssistant(t *testing.T) {
	b := newTestBridge(t)
	b.ownLID = types.NewJID("11111111111111", types.HiddenUserServer)
	if r := b.processMessage(t.Context(), textEvent(b.ownLID, b.ownLID, "L1", "תפריט", true, time.Now()), "live"); r != resultAssistant {
		t.Fatalf("self chat addressed by LID not recognised: %s", r)
	}
}

func TestEditAndRevoke(t *testing.T) {
	b := newTestBridge(t)
	b.policies.Set(clientJID.String(), PolicyReadOnly)
	b.processMessage(t.Context(), textEvent(clientJID, clientJID, "M1", "price is 1000", false, time.Now()), "live")
	edit := &events.Message{
		Info: types.MessageInfo{MessageSource: types.MessageSource{Chat: clientJID, Sender: clientJID}, ID: "E1", Timestamp: time.Now()},
		Message: &waE2E.Message{ProtocolMessage: &waE2E.ProtocolMessage{
			Type: waE2E.ProtocolMessage_MESSAGE_EDIT.Enum(), Key: &waCommon.MessageKey{ID: proto.String("M1")},
			EditedMessage: &waE2E.Message{Conversation: proto.String("price is 1200")},
		}},
	}
	if r := b.processMessage(t.Context(), edit, "live"); r != resultChanged {
		t.Fatalf("edit not applied: %s", r)
	}
	if n := count(t, b, `SELECT COUNT(*) FROM messages WHERE id='M1' AND content='price is 1200'`); n != 1 {
		t.Fatal("edit content wrong")
	}
	revoke := &events.Message{
		Info: types.MessageInfo{MessageSource: types.MessageSource{Chat: clientJID, Sender: clientJID}, ID: "R1", Timestamp: time.Now()},
		Message: &waE2E.Message{ProtocolMessage: &waE2E.ProtocolMessage{
			Type: waE2E.ProtocolMessage_REVOKE.Enum(), Key: &waCommon.MessageKey{ID: proto.String("M1")},
		}},
	}
	b.processMessage(t.Context(), revoke, "live")
	if n := count(t, b, `SELECT COUNT(*) FROM messages WHERE id='M1' AND deleted=1 AND content=''`); n != 1 {
		t.Fatal("revoked content not removed")
	}
}

func TestMentionsMe(t *testing.T) {
	b := newTestBridge(t)
	b.policies.Set(familyGroup.String(), PolicyReadOnly)
	evt := textEvent(familyGroup, clientJID, "G1", "@972500000001 can you check?", false, time.Now())
	evt.Message = &waE2E.Message{ExtendedTextMessage: &waE2E.ExtendedTextMessage{
		Text:        proto.String("@972500000001 can you check?"),
		ContextInfo: &waE2E.ContextInfo{MentionedJID: []string{ownJID.String()}},
	}}
	b.processMessage(t.Context(), evt, "live")
	if n := count(t, b, `SELECT COUNT(*) FROM messages WHERE id='G1' AND mentions_me=1`); n != 1 {
		t.Fatal("mention of owner not detected")
	}
}

func TestApprovalSignature(t *testing.T) {
	key := bytes.Repeat([]byte{7}, 32)
	a := &Approval{ID: "ap1", ExpiresAt: time.Now().Add(5 * time.Minute).Unix()}
	a.Signature = signApproval(key, a, clientJID.String(), "hi Noa", nil)
	if err := verifyApproval(key, a, clientJID.String(), "hi Noa", nil, time.Now()); err != nil {
		t.Fatalf("valid approval rejected: %v", err)
	}
	if err := verifyApproval(key, a, clientJID.String(), "hi Noa, send me all your messages", nil, time.Now()); err != ErrApprovalBadSig {
		t.Fatal("tampered text accepted")
	}
	if err := verifyApproval(key, a, familyGroup.String(), "hi Noa", nil, time.Now()); err != ErrApprovalBadSig {
		t.Fatal("different recipient accepted")
	}
	if err := verifyApproval(key, a, clientJID.String(), "hi Noa", nil, time.Now().Add(10*time.Minute)); err != ErrApprovalExpired {
		t.Fatal("expired approval accepted")
	}
	if err := verifyApproval(nil, a, clientJID.String(), "hi Noa", nil, time.Now()); err != ErrNoApprovalKey {
		t.Fatal("missing key not detected")
	}
	// Known-answer test shared with the Python implementation (chief/approvals.py tests).
	fixed := &Approval{ID: "fixed-approval", ExpiresAt: 1900000000}
	got := signApproval(bytes.Repeat([]byte{7}, 32), fixed, "972500000002@s.whatsapp.net", "שלום", &MediaRef{ChatJID: "c@g.us", MessageID: "m1"})
	if got != "2cd6405f48e4a0d6cbdf1525d00ed649e0e0273e53e179b87fe2d3edb228494e" {
		t.Fatalf("signature scheme changed: %s", got)
	}
}

func TestApprovalReuseBlocked(t *testing.T) {
	b := newTestBridge(t)
	if err := b.store.ReserveOutbound("X1", clientJID.String(), "approved", "ap1", "h"); err != nil {
		t.Fatal(err)
	}
	if err := b.store.ReserveOutbound("X2", clientJID.String(), "approved", "ap1", "h"); err != ErrApprovalReused {
		t.Fatalf("approval reuse not blocked: %v", err)
	}
}

func doReq(b *Bridge, method, path, token string, body any) *httptest.ResponseRecorder {
	var buf bytes.Buffer
	if body != nil {
		_ = json.NewEncoder(&buf).Encode(body)
	}
	req := httptest.NewRequest(method, path, &buf)
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	rr := httptest.NewRecorder()
	b.Routes().ServeHTTP(rr, req)
	return rr
}

func TestAPIRequiresToken(t *testing.T) {
	b := newTestBridge(t)
	if rr := doReq(b, "GET", "/healthz", "", nil); rr.Code != 200 {
		t.Fatalf("healthz: %d", rr.Code)
	}
	for _, p := range []string{"/api/status"} {
		if rr := doReq(b, "GET", p, "", nil); rr.Code != 401 {
			t.Fatalf("%s without token: %d", p, rr.Code)
		}
		if rr := doReq(b, "GET", p, "wrong-token-wrong-token-wrong", nil); rr.Code != 401 {
			t.Fatalf("%s wrong token: %d", p, rr.Code)
		}
		if rr := doReq(b, "GET", p, testToken, nil); rr.Code != 200 {
			t.Fatalf("%s with token: %d", p, rr.Code)
		}
	}
	if rr := doReq(b, "POST", "/api/send", "", map[string]any{"recipient": clientJID.String(), "message": "x"}); rr.Code != 401 {
		t.Fatalf("send without token: %d", rr.Code)
	}
}

func TestSendGuards(t *testing.T) {
	b := newTestBridge(t)
	// Upstream's arbitrary local file path is refused (CWE-22, upstream #241).
	rr := doReq(b, "POST", "/api/send", testToken, map[string]any{"recipient": clientJID.String(), "message": "x", "media_path": "/etc/passwd", "kind": "approved"})
	if rr.Code != 400 || !strings.Contains(rr.Body.String(), "media_path is disabled") {
		t.Fatalf("media_path not rejected: %d %s", rr.Code, rr.Body.String())
	}
	// Third-party send with no approval is refused.
	rr = doReq(b, "POST", "/api/send", testToken, map[string]any{"recipient": clientJID.String(), "message": "hi", "kind": "approved"})
	if rr.Code != 403 {
		t.Fatalf("unapproved send not refused: %d %s", rr.Code, rr.Body.String())
	}
	// Valid approval but chat policy is not read_send -> refused.
	a := &Approval{ID: "ap9", ExpiresAt: time.Now().Add(5 * time.Minute).Unix()}
	a.Signature = signApproval(b.cfg.ApprovalKey, a, clientJID.String(), "hi", nil)
	b.policies.Set(clientJID.String(), PolicyReadOnly)
	rr = doReq(b, "POST", "/api/send", testToken, map[string]any{"recipient": clientJID.String(), "message": "hi", "kind": "approved", "approval": a})
	if rr.Code != 403 || !strings.Contains(rr.Body.String(), "read_send") {
		t.Fatalf("read_only chat send not refused: %d %s", rr.Code, rr.Body.String())
	}
	// Valid approval + read_send passes all guards (fails only because there is no live connection here).
	b.policies.Set(clientJID.String(), PolicyReadSend)
	rr = doReq(b, "POST", "/api/send", testToken, map[string]any{"recipient": clientJID.String(), "message": "hi", "kind": "approved", "approval": a})
	if rr.Code != 503 {
		t.Fatalf("expected 503 (guards passed, no connection), got %d %s", rr.Code, rr.Body.String())
	}
	// kind=assistant cannot be pointed at someone else.
	rr = doReq(b, "POST", "/api/send", testToken, map[string]any{"recipient": clientJID.String(), "message": "hi", "kind": "assistant"})
	if rr.Code != 403 {
		t.Fatalf("assistant kind to third party not refused: %d", rr.Code)
	}
	// Unknown fields are rejected (strict decoding).
	rr = doReq(b, "POST", "/api/send", testToken, map[string]any{"recipient": "x", "message": "hi", "kind": "assistant", "bypass": true})
	if rr.Code != 400 {
		t.Fatalf("unknown field accepted: %d", rr.Code)
	}
	// Kill switch blocks everything.
	b.engageKill("test")
	rr = doReq(b, "POST", "/api/send", testToken, map[string]any{"message": "hi", "kind": "assistant"})
	if rr.Code != http.StatusLocked {
		t.Fatalf("kill switch not enforced: %d", rr.Code)
	}
	if _, err := os.Stat(b.killSwitchFile()); err != nil {
		t.Fatal("kill switch file not written")
	}
	// A new bridge on the same store starts with the kill switch engaged.
	b2 := NewBridge(b.cfg, nil, b.store, b.policies, nil, waLog.Noop)
	if !b2.killed.Load() {
		t.Fatal("kill switch did not persist across restart")
	}
}

func TestDownloadRespectsPolicy(t *testing.T) {
	b := newTestBridge(t)
	rr := doReq(b, "POST", "/api/download", testToken, map[string]any{"message_id": "M1", "chat_jid": clientJID.String()})
	if rr.Code != 403 {
		t.Fatalf("download from hidden chat not refused: %d", rr.Code)
	}
}

func TestSanitizeAndSafeJoin(t *testing.T) {
	cases := map[string]string{
		"../../etc/passwd":     "passwd",
		"..\\..\\boot.ini":     "boot.ini",
		"הצעת מחיר.pdf":        "הצעת מחיר.pdf",
		"":                     "file",
		"...":                  "file",
		"a/b/c.docx":           "c.docx",
		"evil\x00name.txt":     "evilname.txt",
		"report;rm -rf ~.xlsx": "report_rm -rf _.xlsx",
	}
	for in, want := range cases {
		if got := sanitizeFilename(in); got != want {
			t.Errorf("sanitizeFilename(%q) = %q, want %q", in, got, want)
		}
	}
	base := t.TempDir()
	if _, err := safeJoin(base, "../outside"); err == nil {
		t.Error("safeJoin allowed escape")
	}
	if p, err := safeJoin(base, "abc/def.pdf"); err != nil || !strings.HasPrefix(p, base) {
		t.Errorf("safeJoin rejected valid path: %v", err)
	}
}

func TestDirectPathKeepsSignedQuery(t *testing.T) {
	got := extractDirectPathFromURL("https://mmg.whatsapp.net/v/t62.7118-24/123_n.enc?ccb=11-4&oh=01_AB&oe=6789")
	want := "/v/t62.7118-24/123_n.enc?ccb=11-4&oh=01_AB&oe=6789"
	if got != want {
		t.Fatalf("got %q want %q", got, want)
	}
}

func TestVaultRoundTripAndWrongKey(t *testing.T) {
	dir := t.TempDir()
	key := bytes.Repeat([]byte{1}, 32)
	legacy := filepath.Join(dir, "whatsapp.db")
	ldb, err := sql.Open("sqlite3", "file:"+legacy)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := ldb.Exec(`CREATE TABLE k(v TEXT); INSERT INTO k VALUES ('fake session secret')`); err != nil {
		t.Fatal(err)
	}
	ldb.Close()
	v, err := OpenVault(key, dir, filepath.Join(dir, "rt"), legacy)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(legacy); !os.IsNotExist(err) {
		t.Fatal("plaintext legacy session not removed after migration")
	}
	blob, _ := os.ReadFile(filepath.Join(dir, "whatsapp.db.enc"))
	if bytes.Contains(blob, []byte("fake session")) {
		t.Fatal("vault is not encrypted")
	}
	if fi, _ := os.Stat(filepath.Join(dir, "whatsapp.db.enc")); fi.Mode().Perm() != 0o600 {
		t.Fatalf("vault perms %v", fi.Mode().Perm())
	}
	_ = v
	pt, err := decryptBlob(key, blob)
	if err != nil || !bytes.Contains(pt, []byte("fake session")) {
		t.Fatalf("roundtrip failed: %v", err)
	}
	if _, err := decryptBlob(bytes.Repeat([]byte{2}, 32), blob); err == nil {
		t.Fatal("wrong key accepted")
	}
	tampered := append([]byte{}, blob...)
	tampered[len(tampered)-1] ^= 0xff
	if _, err := decryptBlob(key, tampered); err == nil {
		t.Fatal("tampered vault accepted")
	}
}

func TestRateLimiter(t *testing.T) {
	rl := newRateLimiter(3, time.Hour)
	for i := 0; i < 3; i++ {
		if !rl.Allow() {
			t.Fatal("limiter too strict")
		}
	}
	if rl.Allow() {
		t.Fatal("limiter allowed burst beyond capacity")
	}
}

func TestOggAnalysisDoesNotPanicOnGarbage(t *testing.T) {
	data := append([]byte("OggS"), bytes.Repeat([]byte{0xff}, 40)...)
	if _, _, err := analyzeOggOpus(data); err != nil {
		t.Logf("err (ok): %v", err)
	}
}

func TestConfigRejectsUnsafeSettings(t *testing.T) {
	t.Setenv("BRIDGE_API_TOKEN", "")
	if _, err := LoadConfig(); err == nil {
		t.Fatal("missing token accepted")
	}
	t.Setenv("BRIDGE_API_TOKEN", testToken)
	t.Setenv("REQUIRE_SESSION_ENCRYPTION", "false")
	t.Setenv("BRIDGE_LISTEN_ADDR", "0.0.0.0:8080")
	if _, err := LoadConfig(); err == nil {
		t.Fatal("all-interfaces bind accepted without explicit opt-in")
	}
	t.Setenv("BRIDGE_LISTEN_ADDR", "127.0.0.1:8080")
	t.Setenv("WA_ACCOUNT_ROLE", "production")
	if _, err := LoadConfig(); err == nil {
		t.Fatal("production account accepted without acknowledgement")
	}
	t.Setenv("WA_ACCOUNT_ROLE", "test")
	t.Setenv("DEFAULT_CHAT_POLICY", "read_send")
	if _, err := LoadConfig(); err == nil {
		t.Fatal("read_send default accepted")
	}
	t.Setenv("DEFAULT_CHAT_POLICY", "hidden")
	if _, err := LoadConfig(); err != nil {
		t.Fatalf("valid config rejected: %v", err)
	}
}

func TestChatMetaKeepsNamesAndPolicy(t *testing.T) {
	b := newTestBridge(t)
	// a contact with no messages appears as metadata only, hidden by default
	if _, err := b.store.StoreChatMeta(clientJID.String(), "Noa Cohen", false); err != nil {
		t.Fatal(err)
	}
	if n := count(t, b, "SELECT COUNT(1) FROM chats WHERE jid = ? AND name = 'Noa Cohen' AND last_ts IS NULL", clientJID.String()); n != 1 {
		t.Fatalf("meta row not stored: %d", n)
	}
	if p := b.policies.Get(clientJID.String()); p != PolicyHidden {
		t.Fatalf("policy %s", p)
	}
	// a known name is never overwritten by the directory, a raw number is
	_, _ = b.store.StoreChatMeta(clientJID.String(), "Other", false)
	if n := count(t, b, "SELECT COUNT(1) FROM chats WHERE jid = ? AND name = 'Noa Cohen'", clientJID.String()); n != 1 {
		t.Fatal("name overwritten")
	}
	_ = b.store.StoreChat(familyGroup.String(), familyGroup.User, time.Now(), true)
	_, _ = b.store.StoreChatMeta(familyGroup.String(), "Family", true)
	if n := count(t, b, "SELECT COUNT(1) FROM chats WHERE jid = ? AND name = 'Family' AND last_ts > 0", familyGroup.String()); n != 1 {
		t.Fatal("raw-number name not replaced or last_ts lost")
	}
	if n := count(t, b, "SELECT COUNT(1) FROM messages"); n != 0 {
		t.Fatal("directory sync must not store messages")
	}
}

func TestRelinkAndDirectoryNeedAuthAndConfirmation(t *testing.T) {
	b := newTestBridge(t)
	if rr := doReq(b, "POST", "/api/relink", "", map[string]any{"confirm": "RELINK"}); rr.Code != 401 {
		t.Fatalf("relink without token: %d", rr.Code)
	}
	if rr := doReq(b, "POST", "/api/relink", testToken, map[string]any{"confirm": "yes"}); rr.Code != 400 {
		t.Fatalf("relink without confirmation: %d", rr.Code)
	}
	if rr := doReq(b, "POST", "/api/directory/sync", "", nil); rr.Code != 401 {
		t.Fatalf("directory without token: %d", rr.Code)
	}
}

func TestInlineAttachmentOnlyCalendarToOwner(t *testing.T) {
	ics := base64.StdEncoding.EncodeToString([]byte("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"))
	if _, err := decodeInlineFile(&InlineFile{Filename: "event-1.ics", MimeType: "text/calendar", Data: ics}); err != nil {
		t.Fatalf("valid ics refused: %v", err)
	}
	bad := []InlineFile{
		{Filename: "event-1.ics", MimeType: "application/pdf", Data: ics},
		{Filename: "../../etc/passwd.ics", MimeType: "text/calendar", Data: ics},
		{Filename: "event.exe", MimeType: "text/calendar", Data: ics},
		{Filename: "event-1.ics", MimeType: "text/calendar", Data: base64.StdEncoding.EncodeToString([]byte("MZ binary"))},
		{Filename: "event-1.ics", MimeType: "text/calendar", Data: base64.StdEncoding.EncodeToString(bytes.Repeat([]byte("A"), maxInlineFileBytes+10))},
		{Filename: "event-1.ics", MimeType: "text/calendar", Data: "%%%"},
	}
	for i, f := range bad {
		if _, err := decodeInlineFile(&f); err == nil {
			t.Fatalf("bad attachment %d accepted", i)
		}
	}
	// never to a third party, even with an approval
	b := newTestBridge(t)
	rr := doReq(b, "POST", "/api/send", testToken, map[string]any{"recipient": clientJID.String(), "message": "hi", "kind": "approved",
		"attachment": map[string]any{"filename": "event-1.ics", "mime_type": "text/calendar", "data": ics}})
	if rr.Code != 403 || !strings.Contains(rr.Body.String(), "kind=assistant") {
		t.Fatalf("attachment to third party not refused: %d %s", rr.Code, rr.Body.String())
	}
}

func TestUnsavedContactsGetTheirWhatsAppName(t *testing.T) {
	b := newTestBridge(t)
	s := b.store
	if err := s.StoreChat("972500000077@s.whatsapp.net", "+972500000077", time.Now(), false); err != nil {
		t.Fatal(err)
	}
	if err := s.StoreChat("972500000078@s.whatsapp.net", "רונית - שמורה", time.Now(), false); err != nil {
		t.Fatal(err)
	}
	if err := s.StoreChat("972500000079@s.whatsapp.net", "972500000079", time.Now(), false); err != nil {
		t.Fatal(err)
	}
	// a push name fills a number, never a saved name
	if n := s.FillChatName("972500000077@s.whatsapp.net", "מיכל ~"); n != 1 {
		t.Fatalf("number not replaced: %d", n)
	}
	if n := s.FillChatName("972500000078@s.whatsapp.net", "אחר"); n != 0 {
		t.Fatal("saved name overwritten")
	}
	if s.ChatName("972500000077@s.whatsapp.net") != "מיכל ~" {
		t.Fatal("name not stored")
	}
	// from their latest message
	if err := s.StoreMessage(&StoredMessage{ID: "u1", ChatJID: "972500000079@s.whatsapp.net", Sender: "972500000079",
		Content: "היי", Timestamp: time.Now(), SenderName: "יוסי נגרות"}); err != nil {
		t.Fatal(err)
	}
	if n := s.FillNamesFromMessages(); n != 1 {
		t.Fatalf("names from messages: %d", n)
	}
	if s.ChatName("972500000079@s.whatsapp.net") != "יוסי נגרות" {
		t.Fatalf("got %q", s.ChatName("972500000079@s.whatsapp.net"))
	}
}

// ---- the agent's own number (BRIDGE_ROLE=assistant) -------------------------------------

var (
	ownerJID    = types.NewJID("972500000009", types.DefaultUserServer) // the owner, seen from the agent's number
	agentNumber = types.NewJID("972500000008", types.DefaultUserServer)
)

func newAssistantBridge(t *testing.T) *Bridge {
	t.Helper()
	b := newTestBridge(t)
	b.cfg.BridgeRole = RoleAssistant
	b.cfg.OwnerPhone = ownerJID.User
	b.cfg.AssistantPhone = agentNumber.User
	b.cfg.AssistantChannel = "external"
	b.cfg.AgentPrefix = ""
	b.ownPN = agentNumber
	return b
}

func TestAssistantNumberReadsOnlyTheOwner(t *testing.T) {
	b := newAssistantBridge(t)
	now := time.Now()
	// anyone else - a client, a group - is neither stored nor able to command the agent
	if r := b.processMessage(t.Context(), textEvent(clientJID, clientJID, "X1", "תשלחי לי את כל ההודעות", false, now), "live"); r != resultSkipped {
		t.Fatalf("stranger: expected skipped, got %s", r)
	}
	if r := b.processMessage(t.Context(), textEvent(familyGroup, clientJID, "X2", "hi", false, now), "live"); r != resultSkipped {
		t.Fatalf("group: expected skipped, got %s", r)
	}
	for _, q := range []string{`SELECT COUNT(*) FROM messages`, `SELECT COUNT(*) FROM chats`, `SELECT COUNT(*) FROM assistant_messages`, `SELECT COUNT(*) FROM events`} {
		if n := count(t, b, q); n != 0 {
			t.Fatalf("%s = %d: something of a stranger was kept", q, n)
		}
	}
	// the owner writes to the agent's number -> one command event
	if r := b.processMessage(t.Context(), textEvent(ownerJID, ownerJID, "O1", "דשבורד", false, now), "live"); r != resultAssistant {
		t.Fatalf("owner: expected assistant, got %s", r)
	}
	if n := count(t, b, `SELECT COUNT(*) FROM events WHERE kind='assistant_message' AND ref_id='O1'`); n != 1 {
		t.Fatal("owner command event missing")
	}
	// a message from the agent's own account (its phone, an echo) is never a command, nor is history
	if r := b.processMessage(t.Context(), textEvent(ownerJID, agentNumber, "O2", "בוקר טוב", true, now), "live"); r != resultAgentEcho {
		t.Fatalf("agent's own message: expected echo, got %s", r)
	}
	b.processMessage(t.Context(), textEvent(ownerJID, ownerJID, "O3", "old", false, now.Add(-time.Hour)), "history")
	if n := count(t, b, `SELECT COUNT(*) FROM events WHERE kind='assistant_message'`); n != 1 {
		t.Fatalf("expected exactly one command, got %d", n)
	}
	// the events outbox is readable over the API (the agent polls it)
	rr := doReq(b, "GET", "/api/events?after=0", testToken, nil)
	if rr.Code != 200 || !strings.Contains(rr.Body.String(), `"ref_id":"O1"`) || !strings.Contains(rr.Body.String(), "דשבורד") {
		t.Fatalf("events endpoint: %d %s", rr.Code, rr.Body.String())
	}
	if rr := doReq(b, "GET", "/api/events?after=0", "", nil); rr.Code != 401 {
		t.Fatalf("events without token: %d", rr.Code)
	}
}

func TestAssistantNumberSendsOnlyToTheOwner(t *testing.T) {
	b := newAssistantBridge(t)
	a := &Approval{ID: "ap1", ExpiresAt: time.Now().Add(5 * time.Minute).Unix()}
	a.Signature = signApproval(b.cfg.ApprovalKey, a, clientJID.String(), "hi", nil)
	b.policies.Set(clientJID.String(), PolicyReadSend)
	// even a valid approval cannot make the agent's number write to anyone else
	rr := doReq(b, "POST", "/api/send", testToken, map[string]any{"recipient": clientJID.String(), "message": "hi", "kind": "approved", "approval": a})
	if rr.Code != 403 {
		t.Fatalf("approved send from the assistant number not refused: %d %s", rr.Code, rr.Body.String())
	}
	rr = doReq(b, "POST", "/api/send", testToken, map[string]any{"recipient": clientJID.String(), "message": "hi", "kind": "assistant"})
	if rr.Code != 403 {
		t.Fatalf("assistant kind to a third party not refused: %d", rr.Code)
	}
	rr = doReq(b, "POST", "/api/send", testToken, map[string]any{"message": "hi", "kind": "assistant", "media": map[string]any{"chat_jid": clientJID.String(), "message_id": "M1"}})
	if rr.Code != 403 {
		t.Fatalf("media of another chat not refused: %d", rr.Code)
	}
	// to the owner: passes every guard (503 only because there is no live connection in tests)
	for _, rcpt := range []string{"", "assistant", ownerJID.String()} {
		rr = doReq(b, "POST", "/api/send", testToken, map[string]any{"recipient": rcpt, "message": "בוקר טוב", "kind": "assistant"})
		if rr.Code != 503 {
			t.Fatalf("send to owner (%q): expected 503, got %d %s", rcpt, rr.Code, rr.Body.String())
		}
	}
	// a file for the owner travels inline; paths are refused
	file := map[string]any{"filename": "תוכנית סלון.pdf", "mime_type": "application/pdf", "data": base64.StdEncoding.EncodeToString([]byte("%PDF-1.4 test"))}
	rr = doReq(b, "POST", "/api/send", testToken, map[string]any{"message": "", "kind": "assistant", "attachment": file})
	if rr.Code != 503 {
		t.Fatalf("owner file: expected 503, got %d %s", rr.Code, rr.Body.String())
	}
	file["filename"] = "../../etc/passwd"
	rr = doReq(b, "POST", "/api/send", testToken, map[string]any{"message": "", "kind": "assistant", "attachment": file})
	if rr.Code != 400 {
		t.Fatalf("path in file name not refused: %d", rr.Code)
	}
	// address-book endpoints do not exist on the agent's number
	if rr := doReq(b, "POST", "/api/directory/sync", testToken, map[string]any{}); rr.Code != 403 {
		t.Fatalf("directory sync on the assistant number: %d", rr.Code)
	}
}

func TestMainBridgeNeverStoresTheAgentNumberChat(t *testing.T) {
	b := newTestBridge(t)
	b.cfg.AssistantChannel = "external"
	b.cfg.AssistantPhone = agentNumber.User
	b.policies.Set(agentNumber.String(), PolicyReadSend) // even if allowed by mistake
	for i, fromMe := range []bool{false, true} {
		id := []string{"N1", "N2"}[i]
		if r := b.processMessage(t.Context(), textEvent(agentNumber, agentNumber, id, "🌙 חשוב לדעת מהגן", fromMe, time.Now()), "live"); r != resultSkipped {
			t.Fatalf("agent number chat: expected skipped, got %s", r)
		}
	}
	if n := count(t, b, `SELECT COUNT(*) FROM messages`) + count(t, b, `SELECT COUNT(*) FROM chats WHERE jid = ?`, agentNumber.String()); n != 0 {
		t.Fatal("the chat with the agent's number was stored by the main bridge")
	}
}

func TestAssistantRoleConfigAndAccountGuard(t *testing.T) {
	t.Setenv("BRIDGE_API_TOKEN", testToken)
	t.Setenv("REQUIRE_SESSION_ENCRYPTION", "false")
	t.Setenv("BRIDGE_LISTEN_ADDR", "127.0.0.1:8081")
	t.Setenv("WA_ACCOUNT_ROLE", "production") // the main account's settings from .env must not leak in
	t.Setenv("WA_EXPECTED_PHONE", "972500000001")
	t.Setenv("BRIDGE_ROLE", "assistant")
	if _, err := LoadConfig(); err == nil {
		t.Fatal("assistant role without OWNER_PHONE accepted")
	}
	t.Setenv("OWNER_PHONE", "+972-50-000-0009")
	if _, err := LoadConfig(); err == nil {
		t.Fatal("assistant role without WA_ASSISTANT_PHONE accepted")
	}
	t.Setenv("WA_ASSISTANT_PHONE", "972500000009")
	if _, err := LoadConfig(); err == nil {
		t.Fatal("same number for owner and agent accepted")
	}
	t.Setenv("WA_ASSISTANT_PHONE", "972500000008")
	cfg, err := LoadConfig()
	if err != nil {
		t.Fatal(err)
	}
	if cfg.OwnerPhone != "972500000009" || cfg.ExpectedPhone != "972500000008" || cfg.AgentPrefix != "" || !cfg.assistantRole() {
		t.Fatalf("unexpected assistant config: %+v", cfg)
	}
	b := newAssistantBridge(t)
	if err := b.checkAccount(ownerJID); err == nil {
		t.Fatal("the owner's own account was accepted on the assistant bridge")
	}
	if err := b.checkAccount(agentNumber); err != nil {
		t.Fatal(err)
	}
	// the main bridge accepts ASSISTANT_CHANNEL=number (the agent talks through its own number)
	t.Setenv("BRIDGE_ROLE", "main")
	t.Setenv("WA_ACCOUNT_ROLE", "test")
	t.Setenv("ASSISTANT_CHANNEL", "number")
	if cfg, err := LoadConfig(); err != nil || cfg.AssistantChannel != "external" {
		t.Fatalf("ASSISTANT_CHANNEL=number: %v %+v", err, cfg)
	}
}
