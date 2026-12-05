package main

// Permission Enforcement Layer (bridge side). New - upstream stored every
// message from every chat. The agent writes decisions into chat_policy; the
// bridge enforces them *before* anything is written to disk.

import (
	"sync"
	"time"
)

type PolicyCache struct {
	mu       sync.RWMutex
	policies map[string]string
	def      string
	store    *MessageStore
	loadedAt time.Time
}

func NewPolicyCache(store *MessageStore, def string) *PolicyCache {
	pc := &PolicyCache{store: store, def: def, policies: map[string]string{}}
	pc.Reload()
	return pc
}

func (pc *PolicyCache) Reload() error {
	p, err := pc.store.LoadPolicies()
	if err != nil {
		return err
	}
	pc.mu.Lock()
	pc.policies = p
	pc.loadedAt = time.Now()
	pc.mu.Unlock()
	return nil
}

// Get returns the effective policy; chats without a decision get the default
// (hidden unless configured otherwise) - "new chats are blocked by default".
func (pc *PolicyCache) Get(jid string) string {
	pc.mu.RLock()
	defer pc.mu.RUnlock()
	if p, ok := pc.policies[jid]; ok && validPolicy(p) {
		return p
	}
	return pc.def
}

// Set is used by tests and by the reload endpoint path.
func (pc *PolicyCache) Set(jid, policy string) {
	pc.mu.Lock()
	pc.policies[jid] = policy
	pc.mu.Unlock()
}

// Run reloads periodically so a change made by the agent takes effect even if
// the explicit reload call is missed.
func (pc *PolicyCache) Run(stop <-chan struct{}, every time.Duration) {
	t := time.NewTicker(every)
	defer t.Stop()
	for {
		select {
		case <-stop:
			return
		case <-t.C:
			_ = pc.Reload()
		}
	}
}
