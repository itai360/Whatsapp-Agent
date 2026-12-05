package main

// Server-side enforcement of the Secure Message Approval System. New.
//
// The Python agent creates an approval when the owner asks for a message to
// be sent, shows the exact text, and only after the owner types the one-time
// code does it sign (approval_id, recipient, sha256(text), media, expiry) with
// APPROVAL_SIGNING_KEY. The bridge refuses any third-party send without a
// valid, unexpired, never-used signature - so neither the LLM, nor the MCP
// server (which never receives the key), nor a bug in the agent's prompt
// handling can send a message on the owner's behalf without approval.

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"strconv"
	"sync"
	"time"
)

type Approval struct {
	ID        string `json:"id"`
	ExpiresAt int64  `json:"expires_at"`
	Signature string `json:"signature"`
}

type MediaRef struct {
	ChatJID   string `json:"chat_jid"`
	MessageID string `json:"message_id"`
}

func (m *MediaRef) canonical() string {
	if m == nil {
		return "-"
	}
	return m.ChatJID + "/" + m.MessageID
}

func contentSHA256(text string) string {
	sum := sha256.Sum256([]byte(text))
	return hex.EncodeToString(sum[:])
}

// approvalPayload must match chief/approvals.py::_signing_payload exactly.
func approvalPayload(a *Approval, recipient, text string, media *MediaRef) string {
	return "v1|" + a.ID + "|" + recipient + "|" + contentSHA256(text) + "|" + media.canonical() + "|" + strconv.FormatInt(a.ExpiresAt, 10)
}

func signApproval(key []byte, a *Approval, recipient, text string, media *MediaRef) string {
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte(approvalPayload(a, recipient, text, media)))
	return hex.EncodeToString(mac.Sum(nil))
}

var (
	ErrNoApprovalKey   = errors.New("APPROVAL_SIGNING_KEY is not configured: sending to contacts is disabled")
	ErrApprovalMissing = errors.New("a signed owner approval is required to send to this chat")
	ErrApprovalExpired = errors.New("approval expired")
	ErrApprovalBadSig  = errors.New("approval signature does not match recipient/content")
)

func verifyApproval(key []byte, a *Approval, recipient, text string, media *MediaRef, now time.Time) error {
	if len(key) == 0 {
		return ErrNoApprovalKey
	}
	if a == nil || a.ID == "" || a.Signature == "" {
		return ErrApprovalMissing
	}
	if now.Unix() > a.ExpiresAt {
		return ErrApprovalExpired
	}
	if a.ExpiresAt-now.Unix() > 3600 {
		return fmt.Errorf("approval validity window too long")
	}
	want := signApproval(key, a, recipient, text, media)
	got, err := hex.DecodeString(a.Signature)
	if err != nil {
		return ErrApprovalBadSig
	}
	wantB, _ := hex.DecodeString(want)
	if !hmac.Equal(got, wantB) {
		return ErrApprovalBadSig
	}
	return nil
}

// ---- rate limiting ---------------------------------------------------------

type rateLimiter struct {
	mu       sync.Mutex
	capacity float64
	tokens   float64
	perSec   float64
	last     time.Time
}

func newRateLimiter(perWindow int, window time.Duration) *rateLimiter {
	if perWindow < 1 {
		perWindow = 1
	}
	return &rateLimiter{capacity: float64(perWindow), tokens: float64(perWindow), perSec: float64(perWindow) / window.Seconds(), last: time.Now()}
}

func (r *rateLimiter) Allow() bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	now := time.Now()
	r.tokens += now.Sub(r.last).Seconds() * r.perSec
	if r.tokens > r.capacity {
		r.tokens = r.capacity
	}
	r.last = now
	if r.tokens < 1 {
		return false
	}
	r.tokens--
	return true
}
