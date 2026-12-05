package main

// "Catch-up" support (new):
//   * syncDirectory stores chat METADATA (name, group flag) for every joined
//     group and every contact saved in the owner's address book, so the owner
//     can grant permissions to chats that have not written since the device
//     was linked. No message content is read or stored here; the policy
//     model is unchanged (new chats stay hidden by default).
//   * relink unlinks this companion device and exits. The container restarts,
//     shows a new QR code, and WhatsApp sends a fresh history sync - which is
//     now stored for the chats the owner allowed in the meantime. This is the
//     official linked-device mechanism, not a workaround.

import (
	"context"
	"errors"
	"net/http"
	"os"
	"strings"
	"time"

	"go.mau.fi/whatsmeow/types"
)

// StoreChatMeta records a chat without a message timestamp. It never
// overwrites a name we already have and never touches last_ts.
func (store *MessageStore) StoreChatMeta(jid, name string, isGroup bool) (bool, error) {
	res, err := store.db.Exec(`
		INSERT INTO chats (jid, name, is_group, first_seen_at) VALUES (?, ?, ?, ?)
		ON CONFLICT(jid) DO UPDATE SET
			name = CASE WHEN chats.name IS NULL OR chats.name = '' OR chats.name = chats.jid
				OR chats.name = substr(chats.jid, 1, instr(chats.jid, '@') - 1) THEN excluded.name ELSE chats.name END`,
		jid, name, boolInt(isGroup), time.Now().Unix())
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

func contactDisplayName(c types.ContactInfo) string {
	for _, n := range []string{c.FullName, c.FirstName, c.BusinessName} {
		if n != "" {
			return n
		}
	}
	return ""
}

// fillNumberName names an existing chat (and its LID twin) that still shows a
// raw number.
func (b *Bridge) fillNumberName(ctx context.Context, pn types.JID, name string) int {
	n := b.store.FillChatName(pn.String(), name)
	if b.client != nil && b.client.Store != nil && b.client.Store.LIDs != nil {
		if lid, err := b.client.Store.LIDs.GetLIDForPN(ctx, pn); err == nil && !lid.IsEmpty() {
			n += b.store.FillChatName(lid.ToNonAD().String(), name)
		}
	}
	return n
}

type directoryResult struct {
	Groups   int `json:"groups"`
	Contacts int `json:"contacts"`
	Named    int `json:"named"` // chats that showed a number and now show the person's own WhatsApp name
}

// syncDirectory imports joined groups and address-book contacts as chat metadata.
func (b *Bridge) syncDirectory(ctx context.Context) (directoryResult, error) {
	var r directoryResult
	if b.client == nil || !b.client.IsConnected() || b.client.Store.ID == nil {
		return r, errors.New("not connected to WhatsApp")
	}
	own, _ := b.ownIDs()
	groups, err := b.client.GetJoinedGroups(ctx)
	if err != nil {
		b.log.Warnf("directory: could not list groups: %v", err)
	}
	for _, g := range groups {
		if g == nil || g.JID.IsEmpty() {
			continue
		}
		name := g.Name
		if name == "" {
			name = g.JID.User
		}
		if _, err := b.store.StoreChatMeta(g.JID.ToNonAD().String(), name, true); err == nil {
			r.Groups++
		}
	}
	contacts, err := b.client.Store.Contacts.GetAllContacts(ctx)
	if err != nil {
		return r, err
	}
	for jid, c := range contacts {
		// Only people saved in the address book (a full/first name) or businesses -
		// not every push name ever seen in a group.
		if jid.Server != types.DefaultUserServer || jid.User == own.User {
			continue
		}
		name := contactDisplayName(c)
		if name == "" {
			// Not saved in the address book: use the name they set in WhatsApp,
			// but only for chats that already exist (not every group member).
			if pn := strings.TrimSpace(c.PushName); pn != "" {
				r.Named += b.fillNumberName(ctx, jid.ToNonAD(), pn)
			}
			continue
		}
		if _, err := b.store.StoreChatMeta(jid.ToNonAD().String(), name, false); err == nil {
			r.Contacts++
		}
	}
	r.Named += b.store.FillNamesFromMessages()
	b.store.SetKV("directory_synced_at", time.Now().Format(time.RFC3339))
	_ = b.store.AddEvent("directory_sync", "", "", time.Now(), r)
	b.log.Infof("Directory sync: %d groups, %d contacts (metadata only)", r.Groups, r.Contacts)
	return r, nil
}

func (b *Bridge) handleDirectorySync(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 60*time.Second)
	defer cancel()
	res, err := b.syncDirectory(ctx)
	if err != nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]any{"success": false, "message": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"success": true, "groups": res.Groups, "contacts": res.Contacts})
}

// handleRelink unlinks this device so that a new QR pairing triggers a fresh
// history sync. Messages already stored are kept. Requires {"confirm":"RELINK"}.
func (b *Bridge) handleRelink(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Confirm string `json:"confirm"`
	}
	if err := decode(r, &req); err != nil || req.Confirm != "RELINK" {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "message": `confirm must be "RELINK"`})
		return
	}
	if b.client == nil || b.client.Store.ID == nil {
		writeJSON(w, http.StatusConflict, map[string]any{"success": false, "message": "not linked"})
		return
	}
	b.store.SetKV("connection_state", "relinking")
	_ = b.store.AddEvent("connection", "", "", time.Now(), map[string]any{"state": "relinking"})
	writeJSON(w, http.StatusAccepted, map[string]any{"success": true, "message": "unlinking; scan the new QR code in the bridge log"})
	go func() {
		time.Sleep(500 * time.Millisecond)
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if err := b.client.Logout(ctx); err != nil {
			b.log.Warnf("relink: logout request failed (%v); clearing the local session anyway", err)
			b.client.Disconnect()
			_ = b.client.Store.Delete(ctx)
		}
		if b.vault != nil {
			b.vault.Destroy()
		}
		b.log.Infof("relink: device unlinked; exiting so the service restarts with a new QR code")
		os.Exit(0)
	}()
}
