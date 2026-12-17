package main

// MessageStore - originally from lharries/whatsapp-mcp main.go, extended:
//   * WAL mode + busy timeout (the Python agent and MCP server share this DB)
//   * versioned migrations instead of a single CREATE TABLE
//   * INSERT ... ON CONFLICT upsert (upstream used INSERT OR REPLACE, which
//     changes rowid and re-triggers downstream processing)
//   * integer unix timestamps for correct ordering across time zones
//   * chat_policy (written by the agent, enforced here at ingestion)
//   * assistant_messages, events outbox, outbound_messages (loop prevention)

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	_ "github.com/mattn/go-sqlite3"
)

const (
	PolicyHidden     = "hidden"
	PolicyReadOnly   = "read_only"
	PolicyReadSend   = "read_send"
	PolicyNeverStore = "never_store"
)

func validPolicy(p string) bool {
	switch p {
	case PolicyHidden, PolicyReadOnly, PolicyReadSend, PolicyNeverStore:
		return true
	}
	return false
}

// PolicyAllowsStore reports whether message content may be persisted.
func PolicyAllowsStore(p string) bool { return p == PolicyReadOnly || p == PolicyReadSend }

// Message represents a chat message for our client (upstream type, kept).
type Message struct {
	Time      time.Time
	Sender    string
	Content   string
	IsFromMe  bool
	MediaType string
	Filename  string
}

// StoredMessage is the full record written by the ingestion pipeline.
type StoredMessage struct {
	ID            string
	ChatJID       string
	Sender        string // user part (upstream compatibility)
	SenderJID     string
	SenderName    string
	Content       string
	Timestamp     time.Time
	IsFromMe      bool
	MediaType     string
	Filename      string
	MimeType      string
	URL           string
	DirectPath    string
	MediaKey      []byte
	FileSHA256    []byte
	FileEncSHA256 []byte
	FileLength    uint64
	QuotedID      string
	MentionsMe    bool
	Source        string // live | history
}

type MessageStore struct {
	db *sql.DB
}

var migrations = []string{
	// 1 - upstream schema (kept verbatim so existing installs migrate cleanly)
	`CREATE TABLE IF NOT EXISTS chats (
		jid TEXT PRIMARY KEY,
		name TEXT,
		last_message_time TIMESTAMP
	);
	CREATE TABLE IF NOT EXISTS messages (
		id TEXT,
		chat_jid TEXT,
		sender TEXT,
		content TEXT,
		timestamp TIMESTAMP,
		is_from_me BOOLEAN,
		media_type TEXT,
		filename TEXT,
		url TEXT,
		media_key BLOB,
		file_sha256 BLOB,
		file_enc_sha256 BLOB,
		file_length INTEGER,
		PRIMARY KEY (id, chat_jid),
		FOREIGN KEY (chat_jid) REFERENCES chats(jid)
	);`,
	// 2 - hardening / assistant extensions
	`ALTER TABLE chats ADD COLUMN is_group INTEGER DEFAULT 0;
	ALTER TABLE chats ADD COLUMN first_seen_at INTEGER;
	ALTER TABLE chats ADD COLUMN last_ts INTEGER;
	ALTER TABLE messages ADD COLUMN sender_jid TEXT;
	ALTER TABLE messages ADD COLUMN sender_name TEXT;
	ALTER TABLE messages ADD COLUMN ts INTEGER;
	ALTER TABLE messages ADD COLUMN mime_type TEXT;
	ALTER TABLE messages ADD COLUMN direct_path TEXT;
	ALTER TABLE messages ADD COLUMN quoted_id TEXT;
	ALTER TABLE messages ADD COLUMN mentions_me INTEGER DEFAULT 0;
	ALTER TABLE messages ADD COLUMN source TEXT DEFAULT 'live';
	ALTER TABLE messages ADD COLUMN edited_at INTEGER;
	ALTER TABLE messages ADD COLUMN deleted INTEGER DEFAULT 0;
	ALTER TABLE messages ADD COLUMN local_path TEXT;
	UPDATE messages SET ts = CAST(strftime('%s', substr(timestamp, 1, 19)) AS INTEGER) WHERE ts IS NULL;
	CREATE INDEX IF NOT EXISTS idx_messages_chat_ts ON messages(chat_jid, ts);
	CREATE INDEX IF NOT EXISTS idx_messages_ts ON messages(ts);
	CREATE TABLE IF NOT EXISTS chat_policy (
		jid TEXT PRIMARY KEY,
		policy TEXT NOT NULL CHECK (policy IN ('hidden','read_only','read_send','never_store')),
		updated_at INTEGER NOT NULL,
		updated_by TEXT NOT NULL DEFAULT 'owner'
	);
	CREATE TABLE IF NOT EXISTS assistant_messages (
		id TEXT NOT NULL,
		chat_jid TEXT NOT NULL,
		sender_jid TEXT,
		content TEXT,
		ts INTEGER NOT NULL,
		is_from_me INTEGER NOT NULL,
		from_agent INTEGER NOT NULL DEFAULT 0,
		source TEXT NOT NULL DEFAULT 'live',
		media_type TEXT, filename TEXT, mime_type TEXT, url TEXT, direct_path TEXT,
		media_key BLOB, file_sha256 BLOB, file_enc_sha256 BLOB, file_length INTEGER,
		quoted_id TEXT,
		local_path TEXT,
		PRIMARY KEY (id, chat_jid)
	);
	CREATE TABLE IF NOT EXISTS events (
		seq INTEGER PRIMARY KEY AUTOINCREMENT,
		kind TEXT NOT NULL,
		chat_jid TEXT,
		ref_id TEXT,
		ts INTEGER,
		payload TEXT,
		created_at INTEGER NOT NULL
	);
	CREATE TABLE IF NOT EXISTS outbound_messages (
		id TEXT PRIMARY KEY,
		chat_jid TEXT NOT NULL,
		kind TEXT NOT NULL,
		approval_id TEXT UNIQUE,
		content_sha256 TEXT,
		status TEXT NOT NULL,
		server_ts INTEGER,
		error TEXT,
		created_at INTEGER NOT NULL,
		updated_at INTEGER NOT NULL
	);
	CREATE TABLE IF NOT EXISTS bridge_kv (
		key TEXT PRIMARY KEY,
		value TEXT,
		updated_at INTEGER NOT NULL
	);`,
}

// NewMessageStore opens (and migrates) the shared database.
func NewMessageStore(storeDir string) (*MessageStore, error) {
	if err := os.MkdirAll(storeDir, 0o700); err != nil {
		return nil, fmt.Errorf("failed to create store directory: %v", err)
	}
	path := filepath.Join(storeDir, "messages.db")
	db, err := sql.Open("sqlite3", "file:"+path+"?_foreign_keys=on&_journal_mode=WAL&_busy_timeout=10000&_synchronous=NORMAL")
	if err != nil {
		return nil, fmt.Errorf("failed to open message database: %v", err)
	}
	db.SetMaxOpenConns(4)
	if err := migrate(db); err != nil {
		db.Close()
		return nil, err
	}
	_ = os.Chmod(path, 0o600)
	return &MessageStore{db: db}, nil
}

func migrate(db *sql.DB) error {
	if _, err := db.Exec(`CREATE TABLE IF NOT EXISTS schema_migrations (component TEXT NOT NULL, version INTEGER NOT NULL, applied_at INTEGER NOT NULL, PRIMARY KEY (component, version))`); err != nil {
		return err
	}
	var current int
	_ = db.QueryRow(`SELECT COALESCE(MAX(version), 0) FROM schema_migrations WHERE component = 'bridge'`).Scan(&current)
	for i := current; i < len(migrations); i++ {
		tx, err := db.Begin()
		if err != nil {
			return err
		}
		for _, stmt := range splitSQL(migrations[i]) {
			if _, err := tx.Exec(stmt); err != nil {
				// Tolerate re-adding a column on DBs created by an earlier partial run.
				if strings.Contains(err.Error(), "duplicate column name") {
					continue
				}
				tx.Rollback()
				return fmt.Errorf("bridge migration %d failed on %q: %w", i+1, firstLine(stmt), err)
			}
		}
		if _, err := tx.Exec(`INSERT INTO schema_migrations(component, version, applied_at) VALUES ('bridge', ?, ?)`, i+1, time.Now().Unix()); err != nil {
			tx.Rollback()
			return err
		}
		if err := tx.Commit(); err != nil {
			return err
		}
	}
	return nil
}

func splitSQL(s string) []string {
	var out []string
	depth := 0
	start := 0
	for i, r := range s {
		switch r {
		case '(':
			depth++
		case ')':
			depth--
		case ';':
			if depth == 0 {
				if stmt := strings.TrimSpace(s[start:i]); stmt != "" {
					out = append(out, stmt)
				}
				start = i + 1
			}
		}
	}
	if stmt := strings.TrimSpace(s[start:]); stmt != "" {
		out = append(out, stmt)
	}
	return out
}

func firstLine(s string) string {
	if i := strings.IndexByte(s, '\n'); i > 0 {
		return s[:i]
	}
	return s
}

func (store *MessageStore) Close() error { return store.db.Close() }

// StoreChat stores chat metadata. Unlike upstream it never overwrites a known
// name with an empty one, and never moves last_message_time backwards.
func (store *MessageStore) StoreChat(jid, name string, lastMessageTime time.Time, isGroup bool) error {
	ts := lastMessageTime.UTC()
	_, err := store.db.Exec(`
		INSERT INTO chats (jid, name, last_message_time, is_group, first_seen_at, last_ts) VALUES (?, ?, ?, ?, ?, ?)
		ON CONFLICT(jid) DO UPDATE SET
			name = CASE WHEN excluded.name IS NOT NULL AND excluded.name != '' THEN excluded.name ELSE chats.name END,
			last_message_time = CASE WHEN chats.last_ts IS NULL OR excluded.last_ts > chats.last_ts THEN excluded.last_message_time ELSE chats.last_message_time END,
			last_ts = MAX(COALESCE(chats.last_ts, 0), excluded.last_ts),
			is_group = excluded.is_group`,
		jid, name, ts, boolInt(isGroup), time.Now().Unix(), ts.Unix())
	return err
}

// numberNameSQL is true when a chat's stored name is empty or just its number.
const numberNameSQL = `(chats.name IS NULL OR chats.name = '' OR chats.name = chats.jid
	OR chats.name = substr(chats.jid, 1, instr(chats.jid, '@') - 1)
	OR chats.name = '+' || substr(chats.jid, 1, instr(chats.jid, '@') - 1))`

// FillChatName sets the name of an existing one-to-one chat only if it still
// shows a number. Returns 1 when a name was filled.
func (store *MessageStore) FillChatName(jid, name string) int {
	res, err := store.db.Exec(`UPDATE chats SET name = ? WHERE jid = ? AND is_group = 0 AND `+numberNameSQL, name, jid)
	if err != nil {
		return 0
	}
	n, _ := res.RowsAffected()
	return int(n)
}

// FillNamesFromMessages names one-to-one chats that show a number after the
// name the other person set in WhatsApp, as carried by their latest message.
func (store *MessageStore) FillNamesFromMessages() int {
	res, err := store.db.Exec(`UPDATE chats SET name = (
			SELECT m.sender_name FROM messages m WHERE m.chat_jid = chats.jid AND m.is_from_me = 0
			AND m.sender_name IS NOT NULL AND m.sender_name != '' ORDER BY m.ts DESC LIMIT 1)
		WHERE chats.is_group = 0 AND ` + numberNameSQL + ` AND EXISTS (
			SELECT 1 FROM messages m WHERE m.chat_jid = chats.jid AND m.is_from_me = 0
			AND m.sender_name IS NOT NULL AND m.sender_name != '')`)
	if err != nil {
		return 0
	}
	n, _ := res.RowsAffected()
	return int(n)
}

// StoreMessage upserts a message. Callers MUST have checked the chat policy.
func (store *MessageStore) StoreMessage(m *StoredMessage) error {
	if m.Content == "" && m.MediaType == "" {
		return nil
	}
	ts := m.Timestamp.UTC()
	_, err := store.db.Exec(`
		INSERT INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, filename, url,
			media_key, file_sha256, file_enc_sha256, file_length, sender_jid, sender_name, ts, mime_type,
			direct_path, quoted_id, mentions_me, source)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
		ON CONFLICT(id, chat_jid) DO UPDATE SET
			content = CASE WHEN messages.deleted = 1 THEN messages.content ELSE excluded.content END,
			sender_name = COALESCE(NULLIF(excluded.sender_name, ''), messages.sender_name),
			url = COALESCE(NULLIF(excluded.url, ''), messages.url),
			direct_path = COALESCE(NULLIF(excluded.direct_path, ''), messages.direct_path),
			media_key = COALESCE(excluded.media_key, messages.media_key),
			file_sha256 = COALESCE(excluded.file_sha256, messages.file_sha256),
			file_enc_sha256 = COALESCE(excluded.file_enc_sha256, messages.file_enc_sha256),
			source = CASE WHEN messages.source = 'live' THEN 'live' ELSE excluded.source END`,
		m.ID, m.ChatJID, m.Sender, m.Content, ts, m.IsFromMe, m.MediaType, m.Filename, m.URL,
		nilIfEmpty(m.MediaKey), nilIfEmpty(m.FileSHA256), nilIfEmpty(m.FileEncSHA256), m.FileLength,
		m.SenderJID, m.SenderName, ts.Unix(), m.MimeType, m.DirectPath, m.QuotedID, boolInt(m.MentionsMe), m.Source)
	return err
}

// ApplyEdit updates the text of a previously stored message.
func (store *MessageStore) ApplyEdit(chatJID, id, newContent string, at time.Time) (bool, error) {
	res, err := store.db.Exec(`UPDATE messages SET content = ?, edited_at = ? WHERE id = ? AND chat_jid = ? AND deleted = 0`,
		newContent, at.Unix(), id, chatJID)
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

// ApplyRevoke honours "delete for everyone": the content is removed, not kept.
func (store *MessageStore) ApplyRevoke(chatJID, id string) (bool, error) {
	res, err := store.db.Exec(`UPDATE messages SET content = '', deleted = 1, url = NULL, direct_path = NULL, media_key = NULL WHERE id = ? AND chat_jid = ?`, id, chatJID)
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

// GetMessages from a chat (upstream helper, kept).
func (store *MessageStore) GetMessages(chatJID string, limit int) ([]Message, error) {
	rows, err := store.db.Query(
		"SELECT sender, content, ts, is_from_me, COALESCE(media_type,''), COALESCE(filename,'') FROM messages WHERE chat_jid = ? ORDER BY ts DESC LIMIT ?",
		chatJID, limit,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var messages []Message
	for rows.Next() {
		var msg Message
		var ts int64
		if err := rows.Scan(&msg.Sender, &msg.Content, &ts, &msg.IsFromMe, &msg.MediaType, &msg.Filename); err != nil {
			return nil, err
		}
		msg.Time = time.Unix(ts, 0)
		messages = append(messages, msg)
	}
	return messages, nil
}

// ---- policies -------------------------------------------------------------

func (store *MessageStore) LoadPolicies() (map[string]string, error) {
	rows, err := store.db.Query(`SELECT jid, policy FROM chat_policy`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := map[string]string{}
	for rows.Next() {
		var jid, p string
		if err := rows.Scan(&jid, &p); err != nil {
			return nil, err
		}
		out[jid] = p
	}
	return out, rows.Err()
}

// ---- assistant channel ----------------------------------------------------

type AssistantMessage struct {
	StoredMessage
	FromAgent bool
}

func (store *MessageStore) StoreAssistantMessage(m *AssistantMessage) (inserted bool, err error) {
	res, err := store.db.Exec(`
		INSERT INTO assistant_messages (id, chat_jid, sender_jid, content, ts, is_from_me, from_agent, source,
			media_type, filename, mime_type, url, direct_path, media_key, file_sha256, file_enc_sha256, file_length, quoted_id)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
		ON CONFLICT(id, chat_jid) DO NOTHING`,
		m.ID, m.ChatJID, m.SenderJID, m.Content, m.Timestamp.Unix(), boolInt(m.IsFromMe), boolInt(m.FromAgent), m.Source,
		m.MediaType, m.Filename, m.MimeType, m.URL, m.DirectPath, nilIfEmpty(m.MediaKey), nilIfEmpty(m.FileSHA256),
		nilIfEmpty(m.FileEncSHA256), m.FileLength, m.QuotedID)
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

// ---- events outbox --------------------------------------------------------

func (store *MessageStore) AddEvent(kind, chatJID, refID string, ts time.Time, payload any) error {
	var body []byte
	if payload != nil {
		var err error
		if body, err = json.Marshal(payload); err != nil {
			return err
		}
	}
	var tsVal any
	if !ts.IsZero() {
		tsVal = ts.Unix()
	}
	_, err := store.db.Exec(`INSERT INTO events(kind, chat_jid, ref_id, ts, payload, created_at) VALUES (?, ?, ?, ?, ?, ?)`,
		kind, chatJID, refID, tsVal, string(body), time.Now().Unix())
	return err
}

type EventRow struct {
	Seq     int64           `json:"seq"`
	Kind    string          `json:"kind"`
	ChatJID string          `json:"chat_jid"`
	RefID   string          `json:"ref_id"`
	TS      int64           `json:"ts"`
	Payload json.RawMessage `json:"payload"`
}

// ListEvents returns events after a sequence number, and the newest sequence number.
func (store *MessageStore) ListEvents(after int64, limit int) ([]EventRow, int64, error) {
	var last int64
	if err := store.db.QueryRow(`SELECT COALESCE(MAX(seq), 0) FROM events`).Scan(&last); err != nil {
		return nil, 0, err
	}
	rows, err := store.db.Query(`SELECT seq, kind, COALESCE(chat_jid,''), COALESCE(ref_id,''), COALESCE(ts,0),
		COALESCE(payload,'{}') FROM events WHERE seq > ? ORDER BY seq LIMIT ?`, after, limit)
	if err != nil {
		return nil, 0, err
	}
	defer rows.Close()
	out := []EventRow{}
	for rows.Next() {
		var e EventRow
		var payload string
		if err := rows.Scan(&e.Seq, &e.Kind, &e.ChatJID, &e.RefID, &e.TS, &payload); err != nil {
			return nil, 0, err
		}
		if !json.Valid([]byte(payload)) {
			payload = "{}"
		}
		e.Payload = json.RawMessage(payload)
		out = append(out, e)
	}
	return out, last, rows.Err()
}

func (store *MessageStore) PruneEvents(olderThan time.Duration) {
	_, _ = store.db.Exec(`DELETE FROM events WHERE created_at < ?`, time.Now().Add(-olderThan).Unix())
}

// ---- outbound tracking (loop prevention + exactly-once approved sends) ----

var ErrApprovalReused = errors.New("approval already used")

// ReserveOutbound records an outgoing message ID *before* it is sent, so that
// the echo WhatsApp delivers back to us (and any echo after a restart) is
// recognised as the agent's own message.
func (store *MessageStore) ReserveOutbound(id, chatJID, kind, approvalID, contentSHA string) error {
	now := time.Now().Unix()
	var appr any
	if approvalID != "" {
		appr = approvalID
	}
	_, err := store.db.Exec(`INSERT INTO outbound_messages(id, chat_jid, kind, approval_id, content_sha256, status, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, 'sending', ?, ?)`, id, chatJID, kind, appr, contentSHA, now, now)
	if err != nil && strings.Contains(err.Error(), "UNIQUE") && approvalID != "" {
		return ErrApprovalReused
	}
	return err
}

func (store *MessageStore) FinishOutbound(id, status string, serverTS time.Time, errMsg string) {
	var ts any
	if !serverTS.IsZero() {
		ts = serverTS.Unix()
	}
	_, _ = store.db.Exec(`UPDATE outbound_messages SET status = ?, server_ts = ?, error = ?, updated_at = ? WHERE id = ?`,
		status, ts, errMsg, time.Now().Unix(), id)
}

func (store *MessageStore) IsOwnOutbound(id string) bool {
	var n int
	_ = store.db.QueryRow(`SELECT COUNT(1) FROM outbound_messages WHERE id = ?`, id).Scan(&n)
	return n > 0
}

// ---- key/value bridge state ----------------------------------------------

func (store *MessageStore) SetKV(key, value string) {
	_, _ = store.db.Exec(`INSERT INTO bridge_kv(key, value, updated_at) VALUES (?, ?, ?)
		ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at`, key, value, time.Now().Unix())
}

func (store *MessageStore) GetKV(key string) string {
	var v sql.NullString
	_ = store.db.QueryRow(`SELECT value FROM bridge_kv WHERE key = ?`, key).Scan(&v)
	return v.String
}

// ---- media lookups (upstream functions, extended) -------------------------

type MediaInfo struct {
	MediaType, Filename, MimeType, URL, DirectPath, LocalPath string
	MediaKey, FileSHA256, FileEncSHA256                       []byte
	FileLength                                                uint64
	Deleted                                                   bool
}

func (store *MessageStore) GetMediaInfo(id, chatJID string, assistant bool) (*MediaInfo, error) {
	table := "messages"
	deletedCol := "deleted"
	if assistant {
		table = "assistant_messages"
		deletedCol = "0"
	}
	mi := &MediaInfo{}
	var mediaType, filename, mime, url, dpath, lpath sql.NullString
	var flen sql.NullInt64
	var deleted int
	err := store.db.QueryRow(fmt.Sprintf(`SELECT media_type, filename, mime_type, url, direct_path, local_path, media_key, file_sha256, file_enc_sha256, file_length, %s
		FROM %s WHERE id = ? AND chat_jid = ?`, deletedCol, table), id, chatJID).
		Scan(&mediaType, &filename, &mime, &url, &dpath, &lpath, &mi.MediaKey, &mi.FileSHA256, &mi.FileEncSHA256, &flen, &deleted)
	if err != nil {
		return nil, err
	}
	mi.MediaType, mi.Filename, mi.MimeType, mi.URL, mi.DirectPath, mi.LocalPath = mediaType.String, filename.String, mime.String, url.String, dpath.String, lpath.String
	mi.FileLength = uint64(flen.Int64)
	mi.Deleted = deleted == 1
	return mi, nil
}

func (store *MessageStore) SetLocalPath(id, chatJID, rel string, assistant bool) {
	table := "messages"
	if assistant {
		table = "assistant_messages"
	}
	_, _ = store.db.Exec(fmt.Sprintf(`UPDATE %s SET local_path = ? WHERE id = ? AND chat_jid = ?`, table), rel, id, chatJID)
}

func (store *MessageStore) ChatName(jid string) string {
	var name sql.NullString
	_ = store.db.QueryRow("SELECT name FROM chats WHERE jid = ?", jid).Scan(&name)
	return name.String
}

func boolInt(b bool) int {
	if b {
		return 1
	}
	return 0
}

func nilIfEmpty(b []byte) any {
	if len(b) == 0 {
		return nil
	}
	return b
}
