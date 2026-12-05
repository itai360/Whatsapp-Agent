package main

// Session vault - encrypts the whatsmeow session database at rest. New.
//
// whatsmeow keeps the device identity keys and Signal sessions in a plain
// SQLite file (upstream: store/whatsapp.db). Anyone who copies that file can
// impersonate the linked device. The vault keeps only an AES-256-GCM encrypted
// copy on the persistent volume; the decrypted working copy lives in a runtime
// directory that should be a tmpfs (RAM) mount, and is snapshotted back
// periodically and on shutdown.
//
// Trade-off (documented in SECURITY.md): after a hard crash up to one snapshot
// interval of Signal ratchet state can be lost. WhatsApp recovers from that
// with retry receipts; at worst a few messages arrive as "waiting for this
// message" and are re-sent by the sender's device.

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"database/sql"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sync"
	"time"
)

var vaultMagic = []byte("WAVAULT1")

type SessionVault struct {
	key         []byte
	encPath     string // persistent encrypted blob
	runtimePath string // decrypted working DB (tmpfs)
	mu          sync.Mutex
}

func encryptBlob(key, plaintext []byte) ([]byte, error) {
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	nonce := make([]byte, gcm.NonceSize())
	if _, err := io.ReadFull(rand.Reader, nonce); err != nil {
		return nil, err
	}
	out := append([]byte{}, vaultMagic...)
	out = append(out, nonce...)
	return gcm.Seal(out, nonce, plaintext, vaultMagic), nil
}

func decryptBlob(key, blob []byte) ([]byte, error) {
	if len(blob) < len(vaultMagic) || string(blob[:len(vaultMagic)]) != string(vaultMagic) {
		return nil, errors.New("not a session vault file")
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	rest := blob[len(vaultMagic):]
	if len(rest) < gcm.NonceSize() {
		return nil, errors.New("session vault truncated")
	}
	nonce, ct := rest[:gcm.NonceSize()], rest[gcm.NonceSize():]
	pt, err := gcm.Open(nil, nonce, ct, vaultMagic)
	if err != nil {
		return nil, errors.New("session vault decryption failed (wrong SESSION_ENCRYPTION_KEY or corrupted file)")
	}
	return pt, nil
}

// writeFileAtomic writes via a temp file + rename so a crash never leaves a
// half-written vault.
func writeFileAtomic(path string, data []byte, perm os.FileMode) error {
	dir := filepath.Dir(path)
	tmp, err := os.CreateTemp(dir, ".tmp-"+filepath.Base(path)+"-*")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	defer os.Remove(tmpName)
	if err := tmp.Chmod(perm); err != nil {
		tmp.Close()
		return err
	}
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Sync(); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmpName, path)
}

// shred overwrites a plaintext file before removing it (best effort; SSDs and
// copy-on-write filesystems may keep old blocks - see SECURITY.md).
func shred(path string) {
	if fi, err := os.Stat(path); err == nil && fi.Mode().IsRegular() {
		if f, err := os.OpenFile(path, os.O_WRONLY, 0); err == nil {
			zero := make([]byte, 64*1024)
			for written := int64(0); written < fi.Size(); written += int64(len(zero)) {
				if _, err := f.Write(zero); err != nil {
					break
				}
			}
			f.Sync()
			f.Close()
		}
	}
	os.Remove(path)
	os.Remove(path + "-wal")
	os.Remove(path + "-shm")
}

// OpenVault prepares the runtime session DB and returns its path.
// legacyPlain is upstream's unencrypted store/whatsapp.db, migrated if present.
func OpenVault(key []byte, storeDir, runtimeDir, legacyPlain string) (*SessionVault, error) {
	if runtimeDir == "" {
		if fi, err := os.Stat("/dev/shm"); err == nil && fi.IsDir() {
			runtimeDir = "/dev/shm/wa-bridge"
		} else {
			runtimeDir = filepath.Join(storeDir, "runtime")
		}
	}
	if err := os.MkdirAll(runtimeDir, 0o700); err != nil {
		return nil, err
	}
	v := &SessionVault{
		key:         key,
		encPath:     filepath.Join(storeDir, "whatsapp.db.enc"),
		runtimePath: filepath.Join(runtimeDir, "session.db"),
	}
	// Never trust a leftover runtime copy: rebuild it from the vault.
	shred(v.runtimePath)
	blob, err := os.ReadFile(v.encPath)
	switch {
	case err == nil:
		pt, err := decryptBlob(key, blob)
		if err != nil {
			return nil, err
		}
		if err := os.WriteFile(v.runtimePath, pt, 0o600); err != nil {
			return nil, err
		}
	case errors.Is(err, os.ErrNotExist):
		if legacyPlain != "" {
			if data, err := os.ReadFile(legacyPlain); err == nil {
				if err := os.WriteFile(v.runtimePath, data, 0o600); err != nil {
					return nil, err
				}
				if err := v.Snapshot(); err != nil {
					return nil, fmt.Errorf("migrating plaintext session into vault: %w", err)
				}
				shred(legacyPlain)
			}
		}
	default:
		return nil, err
	}
	return v, nil
}

func (v *SessionVault) RuntimePath() string { return v.runtimePath }

// Snapshot copies a consistent image of the live session DB (VACUUM INTO works
// while whatsmeow holds the DB open) and stores it encrypted.
func (v *SessionVault) Snapshot() error {
	v.mu.Lock()
	defer v.mu.Unlock()
	if _, err := os.Stat(v.runtimePath); err != nil {
		return nil // nothing to save yet
	}
	tmp := v.runtimePath + ".snap"
	shred(tmp)
	db, err := sql.Open("sqlite3", "file:"+v.runtimePath+"?_busy_timeout=10000")
	if err != nil {
		return err
	}
	_, err = db.Exec(`VACUUM INTO ?`, tmp)
	db.Close()
	if err != nil {
		return fmt.Errorf("snapshot: %w", err)
	}
	data, err := os.ReadFile(tmp)
	shred(tmp)
	if err != nil {
		return err
	}
	blob, err := encryptBlob(v.key, data)
	if err != nil {
		return err
	}
	return writeFileAtomic(v.encPath, blob, 0o600)
}

func (v *SessionVault) Run(stop <-chan struct{}, every time.Duration, logf func(string, ...any)) {
	t := time.NewTicker(every)
	defer t.Stop()
	for {
		select {
		case <-stop:
			return
		case <-t.C:
			if err := v.Snapshot(); err != nil {
				logf("session snapshot failed: %v", err)
			}
		}
	}
}

// Close takes a final snapshot and removes the plaintext working copy.
func (v *SessionVault) Close() error {
	err := v.Snapshot()
	shred(v.runtimePath)
	return err
}

// Destroy removes the session completely (used by the emergency logout path).
func (v *SessionVault) Destroy() {
	shred(v.runtimePath)
	shred(v.encPath)
}
