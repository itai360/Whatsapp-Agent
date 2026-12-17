package main

// Configuration for the hardened bridge. Everything comes from the
// environment so that no secret ever lives in the source tree.
//
// Upstream (lharries/whatsapp-mcp) hard-coded "store/" paths and port 8080 on
// all interfaces with no authentication. This file is new.

import (
	"encoding/base64"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

type Config struct {
	StoreDir       string // persistent volume (messages.db, encrypted session, media)
	MediaDir       string
	ListenAddr     string // default 127.0.0.1:8080 - never 0.0.0.0 outside docker
	APIToken       string // bearer token required on every /api/* request
	ApprovalKey    []byte // HMAC key shared with the agent's approval system
	SessionKey     []byte // AES-256 key for the encrypted WhatsApp session (optional but recommended)
	RequireSessEnc bool
	RuntimeDir     string // where the decrypted session lives while running (tmpfs recommended)
	SnapshotEvery  time.Duration

	AssistantChannel string // self_chat | external (aliases: meta, number) | none
	AgentPrefix      string // visible marker on agent messages (secondary loop guard)
	DefaultPolicy    string // policy for chats with no explicit decision (hidden)

	// BridgeRole "assistant" runs this bridge on the agent's OWN WhatsApp number: it talks only to the owner
	// (OwnerPhone), so her phone shows the agent as a separate contact and notifies her. Nothing else is
	// stored. On the main bridge, AssistantPhone names that number so its chat is never stored or analysed.
	BridgeRole     string // main | assistant
	OwnerPhone     string // assistant role: the only number this bridge reads from and sends to
	AssistantPhone string // the agent's own number (main role: dropped; assistant role: the expected account)

	AccountRole   string // test | production
	ExpectedPhone string // if set, refuse to run with any other account
	ProductionAck string
	PairPhone     string // optional: phone-number pairing code instead of QR

	MaxMediaBytes       int64
	AssistantSendPerMin int
	ApprovedSendPerHour int
	HistorySyncDays     int // days of history WhatsApp sends when this device is linked (0 = WhatsApp default)
}

const productionAckValue = "I_UNDERSTAND_THE_UNOFFICIAL_API_RISK"

func getenv(key, def string) string {
	if v, ok := os.LookupEnv(key); ok && strings.TrimSpace(v) != "" {
		return strings.TrimSpace(v)
	}
	return def
}

// readSecret reads KEY or KEY_FILE (docker secrets style).
func readSecret(key string) (string, error) {
	if path := getenv(key+"_FILE", ""); path != "" {
		b, err := os.ReadFile(path)
		if err != nil {
			return "", fmt.Errorf("reading %s_FILE: %w", key, err)
		}
		return strings.TrimSpace(string(b)), nil
	}
	return getenv(key, ""), nil
}

func decodeKey(name, raw string) ([]byte, error) {
	if raw == "" {
		return nil, nil
	}
	for _, enc := range []*base64.Encoding{base64.StdEncoding, base64.RawStdEncoding, base64.URLEncoding, base64.RawURLEncoding} {
		if b, err := enc.DecodeString(raw); err == nil && len(b) == 32 {
			return b, nil
		}
	}
	return nil, fmt.Errorf("%s must be 32 random bytes, base64-encoded (generate with: openssl rand -base64 32)", name)
}

func atoiDefault(key string, def int) int {
	v := getenv(key, "")
	if v == "" {
		return def
	}
	n, err := strconv.Atoi(v)
	if err != nil {
		return def
	}
	return n
}

func LoadConfig() (*Config, error) {
	c := &Config{
		StoreDir:            getenv("STORE_DIR", "store"),
		ListenAddr:          getenv("BRIDGE_LISTEN_ADDR", "127.0.0.1:8080"),
		AssistantChannel:    getenv("ASSISTANT_CHANNEL", "self_chat"),
		AgentPrefix:         getenv("AGENT_PREFIX", "🤖"),
		DefaultPolicy:       getenv("DEFAULT_CHAT_POLICY", PolicyHidden),
		AccountRole:         getenv("WA_ACCOUNT_ROLE", "test"),
		ExpectedPhone:       digitsOnly(getenv("WA_EXPECTED_PHONE", "")),
		ProductionAck:       getenv("WA_PRODUCTION_ACK", ""),
		PairPhone:           digitsOnly(getenv("WA_PAIR_PHONE", "")),
		RequireSessEnc:      getenv("REQUIRE_SESSION_ENCRYPTION", "true") == "true",
		MaxMediaBytes:       int64(atoiDefault("MAX_MEDIA_MB", 64)) * 1024 * 1024,
		AssistantSendPerMin: atoiDefault("ASSISTANT_SEND_PER_MIN", 30),
		ApprovedSendPerHour: atoiDefault("APPROVED_SEND_PER_HOUR", 20),
		SnapshotEvery:       time.Duration(atoiDefault("SESSION_SNAPSHOT_SECONDS", 60)) * time.Second,
		HistorySyncDays:     atoiDefault("HISTORY_SYNC_DAYS", 90),
		BridgeRole:          getenv("BRIDGE_ROLE", RoleMain),
		OwnerPhone:          digitsOnly(getenv("OWNER_PHONE", "")),
		AssistantPhone:      digitsOnly(getenv("WA_ASSISTANT_PHONE", "")),
	}
	if c.HistorySyncDays < 0 || c.HistorySyncDays > 3650 {
		return nil, fmt.Errorf("HISTORY_SYNC_DAYS must be between 0 and 3650 (got %d)", c.HistorySyncDays)
	}
	c.MediaDir = getenv("MEDIA_DIR", filepath.Join(c.StoreDir, "media"))
	c.RuntimeDir = getenv("SESSION_RUNTIME_DIR", "")

	var err error
	if c.APIToken, err = readSecret("BRIDGE_API_TOKEN"); err != nil {
		return nil, err
	}
	if len(c.APIToken) < 24 {
		return nil, errors.New("BRIDGE_API_TOKEN (or BRIDGE_API_TOKEN_FILE) must be set to a random value of at least 24 characters - the bridge refuses to run an unauthenticated API")
	}
	rawApproval, err := readSecret("APPROVAL_SIGNING_KEY")
	if err != nil {
		return nil, err
	}
	if c.ApprovalKey, err = decodeKey("APPROVAL_SIGNING_KEY", rawApproval); err != nil {
		return nil, err
	}
	rawSession, err := readSecret("SESSION_ENCRYPTION_KEY")
	if err != nil {
		return nil, err
	}
	if c.SessionKey, err = decodeKey("SESSION_ENCRYPTION_KEY", rawSession); err != nil {
		return nil, err
	}
	if c.SessionKey == nil && c.RequireSessEnc {
		return nil, errors.New("SESSION_ENCRYPTION_KEY is not set. Set it (openssl rand -base64 32) or explicitly opt out with REQUIRE_SESSION_ENCRYPTION=false")
	}

	switch c.AssistantChannel {
	case "meta", "number":
		// the agent talks to the owner elsewhere: the official Cloud API, or its own number (BRIDGE_ROLE=assistant)
		c.AssistantChannel = "external"
	case "self_chat", "external", "none":
	default:
		return nil, fmt.Errorf("ASSISTANT_CHANNEL must be self_chat, external or none (got %q)", c.AssistantChannel)
	}
	if !validPolicy(c.DefaultPolicy) || c.DefaultPolicy == PolicyReadSend {
		return nil, fmt.Errorf("DEFAULT_CHAT_POLICY must be hidden, never_store or read_only (got %q)", c.DefaultPolicy)
	}
	switch c.BridgeRole {
	case RoleMain:
	case RoleAssistant:
		if len(c.OwnerPhone) < 8 {
			return nil, errors.New("BRIDGE_ROLE=assistant requires OWNER_PHONE (the owner's own number, digits) - the only number it talks to")
		}
		if c.AssistantPhone == "" {
			return nil, errors.New("BRIDGE_ROLE=assistant requires WA_ASSISTANT_PHONE (the agent's own number) so no other account can be linked by mistake")
		}
		if c.AssistantPhone == c.OwnerPhone {
			return nil, errors.New("WA_ASSISTANT_PHONE must be a different number from OWNER_PHONE")
		}
		// a dedicated number that only ever messages the owner: not the business account
		c.ExpectedPhone = c.AssistantPhone
		c.AccountRole = "test"
		c.AssistantChannel = "external"
		c.AgentPrefix = ""
		c.PairPhone = digitsOnly(getenv("WA_ASSISTANT_PAIR_PHONE", ""))
		if err := c.checkListen(); err != nil {
			return nil, err
		}
		return c, nil
	default:
		return nil, fmt.Errorf("BRIDGE_ROLE must be main or assistant (got %q)", c.BridgeRole)
	}
	switch c.AccountRole {
	case "test":
	case "production":
		if c.ProductionAck != productionAckValue {
			return nil, fmt.Errorf("WA_ACCOUNT_ROLE=production requires WA_PRODUCTION_ACK=%s. This bridge uses an unofficial WhatsApp Web protocol; linking a real business number can get it restricted", productionAckValue)
		}
		if c.ExpectedPhone == "" {
			return nil, errors.New("WA_ACCOUNT_ROLE=production requires WA_EXPECTED_PHONE so the wrong account can never be linked by accident")
		}
	default:
		return nil, fmt.Errorf("WA_ACCOUNT_ROLE must be test or production (got %q)", c.AccountRole)
	}

	if err := c.checkListen(); err != nil {
		return nil, err
	}
	return c, nil
}

const (
	RoleMain      = "main"
	RoleAssistant = "assistant"
)

func (c *Config) checkListen() error {
	host, _, err := net.SplitHostPort(c.ListenAddr)
	if err != nil {
		return fmt.Errorf("invalid BRIDGE_LISTEN_ADDR %q: %w", c.ListenAddr, err)
	}
	if host == "" || host == "0.0.0.0" || host == "::" {
		if getenv("BRIDGE_ALLOW_ALL_INTERFACES", "false") != "true" {
			return errors.New("BRIDGE_LISTEN_ADDR binds all interfaces. Use 127.0.0.1, or set BRIDGE_ALLOW_ALL_INTERFACES=true only inside an isolated docker network with no published port")
		}
	}
	return nil
}

// assistantRole: this bridge is the agent's own number.
func (c *Config) assistantRole() bool { return c.BridgeRole == RoleAssistant }

func digitsOnly(s string) string {
	var b strings.Builder
	for _, r := range s {
		if r >= '0' && r <= '9' {
			b.WriteRune(r)
		}
	}
	return b.String()
}
