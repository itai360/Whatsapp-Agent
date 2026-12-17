package main

// Entry point. Structure follows upstream main(): open stores, create the
// whatsmeow client, pair by QR if needed, start the REST API, wait for a
// signal. Added: config validation, encrypted session vault, account identity
// guard (never silently link the wrong / real business number), phone pairing
// code option, connection-state tracking, automatic send pause on temporary
// bans, graceful shutdown that snapshots the session.

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"github.com/mdp/qrterminal"
	"go.mau.fi/whatsmeow"
	waStore "go.mau.fi/whatsmeow/store"
	"go.mau.fi/whatsmeow/store/sqlstore"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"
)

func (b *Bridge) handleEvent(evt interface{}) {
	ctx := context.Background()
	switch v := evt.(type) {
	case *events.Message:
		b.processMessage(ctx, v, "live")
	case *events.HistorySync:
		b.handleHistorySync(ctx, v)
	case *events.Connected:
		b.refreshOwnIDs()
		b.store.SetKV("connection_state", "connected")
		b.store.SetKV("last_connected_at", fmt.Sprint(time.Now().Unix()))
		_ = b.store.AddEvent("connection", "", "", time.Now(), map[string]any{"state": "connected"})
		b.log.Infof("Connected to WhatsApp")
		if b.cfg.assistantRole() {
			return // the agent's number keeps no address book
		}
		go func() {
			// let the initial app-state sync populate contacts first
			time.Sleep(20 * time.Second)
			ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
			defer cancel()
			if _, err := b.syncDirectory(ctx); err != nil {
				b.log.Warnf("directory sync: %v", err)
			}
		}()
	case *events.Disconnected:
		b.store.SetKV("connection_state", "disconnected")
		b.store.SetKV("last_disconnected_at", fmt.Sprint(time.Now().Unix()))
	case *events.OfflineSyncCompleted:
		b.store.SetKV("offline_sync_completed_at", fmt.Sprint(time.Now().Unix()))
	case *events.PairSuccess:
		b.refreshOwnIDs()
		if err := b.checkAccount(v.ID); err != nil {
			b.log.Errorf("%v", err)
			b.store.SetKV("connection_state", "wrong_account")
			go func() {
				ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
				defer cancel()
				_ = b.client.Logout(ctx)
				if b.vault != nil {
					b.vault.Destroy()
				}
				os.Exit(3)
			}()
			return
		}
		if b.vault != nil {
			_ = b.vault.Snapshot()
		}
	case *events.LoggedOut:
		b.store.SetKV("connection_state", "logged_out")
		_ = b.store.AddEvent("connection", "", "", time.Now(), map[string]any{"state": "logged_out", "reason": v.Reason.String()})
		b.log.Warnf("Device logged out, please scan QR code to log in again")
	case *events.TemporaryBan:
		// Protective pause: stop all sending until the owner explicitly resumes.
		b.engageKill("temporary_ban: " + v.String())
		b.log.Errorf("WhatsApp temporary ban received (%s) - all sending paused", v.String())
	case *events.ClientOutdated:
		b.store.SetKV("connection_state", "client_outdated")
		_ = b.store.AddEvent("connection", "", "", time.Now(), map[string]any{"state": "client_outdated"})
		b.log.Errorf("WhatsApp rejected this client as outdated (405). Rebuild with an updated whatsmeow (go get go.mau.fi/whatsmeow@latest).")
	case *events.StreamReplaced:
		b.store.SetKV("connection_state", "stream_replaced")
		b.log.Errorf("Another process connected with this session; this instance was disconnected")
	}
}

// checkAccount refuses accounts other than the configured one.
func (b *Bridge) checkAccount(id types.JID) error {
	own := id.User
	if b.cfg.assistantRole() && own == b.cfg.OwnerPhone {
		return fmt.Errorf("the assistant bridge was linked to the owner's own number +%s - it must be the agent's separate number (WA_ASSISTANT_PHONE). Logging out and deleting the session (safety guard)", own)
	}
	if b.cfg.ExpectedPhone != "" && own != b.cfg.ExpectedPhone {
		return fmt.Errorf("linked account +%s does not match WA_EXPECTED_PHONE=+%s - logging out and deleting the session (safety guard)", own, b.cfg.ExpectedPhone)
	}
	if b.cfg.ExpectedPhone == "" {
		b.log.Warnf("WA_EXPECTED_PHONE is not set: cannot verify that +%s is your TEST account. Set it to prevent linking the wrong number.", own)
	}
	return nil
}

func (b *Bridge) connect() error {
	client := b.client
	if client.Store.ID != nil {
		if err := b.checkAccount(*client.Store.ID); err != nil {
			return err
		}
		return client.Connect()
	}
	// New device: pair by QR (upstream) or by phone pairing code.
	qrChan, _ := client.GetQRChannel(context.Background())
	if err := client.Connect(); err != nil {
		return fmt.Errorf("failed to connect: %w", err)
	}
	fmt.Println("\n⚠️  This bridge uses the unofficial WhatsApp Web protocol (whatsmeow).")
	if b.cfg.assistantRole() {
		fmt.Printf("   ASSISTANT number: scan with the phone of +%s (the agent's own number), NOT with your own phone.\n", b.cfg.AssistantPhone)
	} else {
		fmt.Println("   Link a TEST number first. Linking a production business number can get it restricted.")
	}
	if b.cfg.PairPhone != "" {
		code, err := client.PairPhone(context.Background(), b.cfg.PairPhone, true, whatsmeow.PairClientChrome, "Chrome (Linux)")
		if err != nil {
			return fmt.Errorf("phone pairing failed: %w", err)
		}
		fmt.Printf("\nEnter this pairing code in WhatsApp > Linked devices > Link with phone number: %s\n", code)
	}
	deadline := time.After(3 * time.Minute)
	for {
		select {
		case evt, ok := <-qrChan:
			if !ok {
				return errors.New("QR channel closed before pairing succeeded")
			}
			switch evt.Event {
			case "code":
				if b.cfg.PairPhone == "" {
					fmt.Println("\nScan this QR code with your WhatsApp app:")
					qrterminal.GenerateHalfBlock(evt.Code, qrterminal.L, os.Stdout)
				}
			case "success":
				fmt.Println("\nSuccessfully connected and authenticated!")
				return nil
			case "timeout":
				return errors.New("timeout waiting for QR code scan")
			default:
				if evt.Error != nil {
					return fmt.Errorf("pairing error: %w", evt.Error)
				}
			}
		case <-deadline:
			return errors.New("timeout waiting for QR code scan")
		}
	}
}

// healthcheck is used by the container HEALTHCHECK (no curl in the image):
// `whatsapp-bridge healthcheck` exits 0 when /healthz answers.
func healthcheck() int {
	_, port, err := net.SplitHostPort(getenv("BRIDGE_LISTEN_ADDR", "127.0.0.1:8080"))
	if err != nil {
		return 1
	}
	c := http.Client{Timeout: 3 * time.Second}
	resp, err := c.Get("http://127.0.0.1:" + port + "/healthz")
	if err != nil {
		return 1
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return 1
	}
	return 0
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "healthcheck" {
		os.Exit(healthcheck())
	}
	logger := waLog.Stdout("Client", getenv("LOG_LEVEL", "INFO"), true)
	logger.Infof("Starting WhatsApp bridge...")

	cfg, err := LoadConfig()
	if err != nil {
		logger.Errorf("Configuration error: %v", err)
		os.Exit(2)
	}
	if err := os.MkdirAll(cfg.StoreDir, 0o700); err != nil {
		logger.Errorf("Failed to create store directory: %v", err)
		os.Exit(1)
	}
	_ = os.MkdirAll(cfg.MediaDir, 0o700)

	messageStore, err := NewMessageStore(cfg.StoreDir)
	if err != nil {
		logger.Errorf("Failed to initialize message store: %v", err)
		os.Exit(1)
	}
	defer messageStore.Close()

	// Session storage: encrypted vault (default) or plaintext with a warning.
	legacy := filepath.Join(cfg.StoreDir, "whatsapp.db")
	sessionPath := legacy
	var vault *SessionVault
	if cfg.SessionKey != nil {
		if vault, err = OpenVault(cfg.SessionKey, cfg.StoreDir, cfg.RuntimeDir, legacy); err != nil {
			logger.Errorf("Session vault: %v", err)
			os.Exit(1)
		}
		sessionPath = vault.RuntimePath()
		logger.Infof("Session credentials are encrypted at rest (runtime copy in %s)", filepath.Dir(sessionPath))
	} else {
		logger.Warnf("SESSION ENCRYPTION DISABLED: WhatsApp credentials are stored in plaintext at %s", sessionPath)
	}

	if cfg.HistorySyncDays > 0 {
		// Applies at pairing time: how much history WhatsApp sends to this
		// linked device. Messages of chats that are not allowed are still dropped.
		waStore.DeviceProps.RequireFullSync = proto.Bool(true)
		waStore.DeviceProps.HistorySyncConfig.FullSyncDaysLimit = proto.Uint32(uint32(cfg.HistorySyncDays))
	}

	dbLog := waLog.Stdout("Database", getenv("LOG_LEVEL", "INFO"), true)
	ctx := context.Background()
	container, err := sqlstore.New(ctx, "sqlite3", "file:"+sessionPath+"?_foreign_keys=on&_busy_timeout=10000", dbLog)
	if err != nil {
		logger.Errorf("Failed to connect to database: %v", err)
		os.Exit(1)
	}
	_ = os.Chmod(sessionPath, 0o600)
	deviceStore, err := container.GetFirstDevice(ctx)
	if err != nil {
		logger.Errorf("Failed to get device: %v", err)
		os.Exit(1)
	}
	client := whatsmeow.NewClient(deviceStore, logger)
	if client == nil {
		logger.Errorf("Failed to create WhatsApp client")
		os.Exit(1)
	}

	policies := NewPolicyCache(messageStore, cfg.DefaultPolicy)
	bridge := NewBridge(cfg, client, messageStore, policies, vault, logger)
	bridge.reconnect = bridge.connect
	client.AddEventHandler(bridge.handleEvent)

	stop := make(chan struct{})
	go policies.Run(stop, 5*time.Second)
	if vault != nil {
		go vault.Run(stop, cfg.SnapshotEvery, logger.Warnf)
	}
	go func() {
		t := time.NewTicker(time.Hour)
		defer t.Stop()
		for {
			select {
			case <-stop:
				return
			case <-t.C:
				messageStore.PruneEvents(7 * 24 * time.Hour)
			}
		}
	}()

	srv := &http.Server{
		Addr:              cfg.ListenAddr,
		Handler:           bridge.Routes(),
		ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout:       30 * time.Second,
		WriteTimeout:      180 * time.Second,
	}
	go func() {
		logger.Infof("REST API listening on %s (bearer token required)", cfg.ListenAddr)
		if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			logger.Errorf("REST API server error: %v", err)
			os.Exit(1)
		}
	}()

	if bridge.killed.Load() {
		logger.Warnf("Kill switch is engaged - NOT connecting to WhatsApp. Resume with: chief resume (or POST /api/resume)")
		messageStore.SetKV("connection_state", "killed")
	} else if err := bridge.connect(); err != nil {
		logger.Errorf("%v", err)
		messageStore.SetKV("connection_state", "error")
		if client.Store.ID == nil {
			os.Exit(1)
		}
	} else {
		bridge.refreshOwnIDs()
		fmt.Println("\n✓ Connected to WhatsApp. REST server is running. Press Ctrl+C to disconnect and exit.")
	}

	exitChan := make(chan os.Signal, 1)
	signal.Notify(exitChan, syscall.SIGINT, syscall.SIGTERM)
	<-exitChan

	fmt.Println("Disconnecting...")
	close(stop)
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	_ = srv.Shutdown(shutdownCtx)
	cancel()
	client.Disconnect()
	messageStore.SetKV("connection_state", "stopped")
	if vault != nil {
		if err := vault.Close(); err != nil {
			logger.Errorf("Final session snapshot failed: %v", err)
		}
	}
}

// requestHistorySync - upstream helper (kept; requests older messages on demand).
func requestHistorySync(client *whatsmeow.Client) error {
	if client == nil || !client.IsConnected() || client.Store.ID == nil {
		return errors.New("client is not connected/logged in")
	}
	historyMsg := client.BuildHistorySyncRequest(nil, 100)
	if historyMsg == nil {
		return errors.New("failed to build history sync request")
	}
	_, err := client.SendMessage(context.Background(), client.Store.ID.ToNonAD(), historyMsg, whatsmeow.SendRequestExtra{Peer: true})
	return err
}
