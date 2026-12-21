package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"image/png"
	"net/http/httptest"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"go.mau.fi/whatsmeow"
)

type fakeSession struct {
	connected, loggedIn atomic.Bool
	saved               bool
	connects, qrCalls   int
	connectError        error
}

func (f *fakeSession) IsConnected() bool         { return f.connected.Load() }
func (f *fakeSession) IsLoggedIn() bool          { return f.loggedIn.Load() }
func (f *fakeSession) HasSession() bool          { return f.saved }
func (f *fakeSession) Native() *whatsmeow.Client { return nil }
func (f *fakeSession) Connect() error {
	f.connects++
	if f.connectError != nil {
		return f.connectError
	}
	f.connected.Store(true)
	f.loggedIn.Store(f.saved)
	return nil
}
func (f *fakeSession) Disconnect() { f.connected.Store(false); f.loggedIn.Store(false) }
func (f *fakeSession) GetQRChannel(context.Context) (<-chan whatsmeow.QRChannelItem, error) {
	f.qrCalls++
	return make(chan whatsmeow.QRChannelItem), nil
}

func TestSessionReconnectPreservesCredentials(t *testing.T) {
	client := &fakeSession{saved: true}
	factories := 0
	m := NewSessionManager(func(fresh bool) (sessionClient, error) { factories++; return client, nil })
	m.step(context.Background())
	m.step(context.Background())
	if m.Snapshot(true).State != "connected" {
		t.Fatal(m.Snapshot(true))
	}
	client.Disconnect()
	m.step(context.Background())
	m.step(context.Background())
	if client.connects != 2 || client.qrCalls != 0 || factories != 1 {
		t.Fatal("Did not reuse valid session")
	}
}

func TestSessionLogoutPairingAndExpiredQR(t *testing.T) {
	now := time.Now()
	old := &fakeSession{saved: true}
	fresh := &fakeSession{}
	m := NewSessionManager(func(reset bool) (sessionClient, error) {
		if reset {
			return fresh, nil
		}
		return old, nil
	})
	m.now = func() time.Time { return now }
	m.step(context.Background())
	m.step(context.Background())
	m.handleEvent(sessionEvent{old, "logged_out"})
	now = now.Add(2 * time.Second)
	m.step(context.Background())
	if m.Current() != fresh || fresh.qrCalls != 1 {
		t.Fatal("New pairing was not started")
	}
	m.handleQR(whatsmeow.QRChannelItem{Event: "code", Code: "test-login-code", Timeout: 20 * time.Second})
	status := m.Snapshot(true)
	if !status.LoginRequired || !status.QRAvailable || status.QRPNG == "" {
		t.Fatal(status)
	}
	decoded, err := base64.StdEncoding.DecodeString(status.QRPNG)
	if err != nil {
		t.Fatal(err)
	}
	image, err := png.Decode(bytes.NewReader(decoded))
	if err != nil || image.Bounds().Dx() < 100 {
		t.Fatal("Invalid login QR image", err)
	}
	if m.Snapshot(false).QRPNG != "" {
		t.Fatal("Status must not expose login image")
	}
	// Old clients cannot reset the replacement session.
	m.handleEvent(sessionEvent{old, "logged_out"})
	if m.Snapshot(true).QRPNG != status.QRPNG {
		t.Fatal("Stale event changed login")
	}
	now = now.Add(21 * time.Second)
	if m.Snapshot(true).QRAvailable || m.Snapshot(true).QRPNG != "" {
		t.Fatal("Expired QR exposed")
	}
	m.handleQR(whatsmeow.QRChannelItem{Event: "code", Code: "renewed-login-code", Timeout: 20 * time.Second})
	if !m.Snapshot(true).QRAvailable {
		t.Fatal("QR did not renew")
	}
	fresh.saved = true
	fresh.loggedIn.Store(true)
	m.handleQR(whatsmeow.QRChannelItem{Event: "success"})
	m.step(context.Background())
	if m.Snapshot(true).State != "connected" || m.Snapshot(true).QRPNG != "" {
		t.Fatal("QR not cleared after login")
	}
}

func TestSessionRetryBackoffAndTimeout(t *testing.T) {
	now := time.Now()
	client := &fakeSession{saved: true, connectError: errors.New("offline")}
	m := NewSessionManager(func(bool) (sessionClient, error) { return client, nil })
	m.now = func() time.Time { return now }
	m.step(context.Background())
	for i := 0; i < 100; i++ {
		m.Wake()
		m.step(context.Background())
	}
	if client.connects != 1 {
		t.Fatal("Concurrent requests bypassed backoff")
	}
	for i := 0; i < 8; i++ {
		status := m.Snapshot(false)
		if status.NextRetryAt == nil || status.NextRetryAt.Sub(now) > time.Minute {
			t.Fatal("Invalid retry delay")
		}
		now = *status.NextRetryAt
		m.step(context.Background())
	}
	client.connectError = nil
	now = m.next
	m.step(context.Background())
	m.step(context.Background())
	if m.Snapshot(false).State != "connected" {
		t.Fatal("Failed to recover")
	}
	// Exhausted QR channels must restart pairing instead of exiting the bridge.
	client.saved = false
	client.Disconnect()
	m.step(context.Background())
	calls := client.qrCalls
	m.handleQR(whatsmeow.QRChannelItem{Event: "timeout"})
	now = m.next
	m.step(context.Background())
	if client.qrCalls != calls+1 {
		t.Fatal("Pairing was not restarted")
	}
}

func TestSessionPermanentFailureDoesNotLoop(t *testing.T) {
	client := &fakeSession{saved: true}
	m := NewSessionManager(func(bool) (sessionClient, error) { return client, nil })
	m.step(context.Background())
	m.handleEvent(sessionEvent{client, "blocked"})
	for i := 0; i < 100; i++ {
		m.Wake()
		m.step(context.Background())
	}
	if client.connects != 1 || m.Snapshot(false).State != "action_required" {
		t.Fatal("Permanent failure retried")
	}
}

func TestAuthenticationHTTPAndConcurrentSnapshots(t *testing.T) {
	client := &fakeSession{}
	m := NewSessionManager(func(bool) (sessionClient, error) { return client, nil })
	m.step(context.Background())
	m.handleQR(whatsmeow.QRChannelItem{Event: "code", Code: "login-test", Timeout: time.Minute})
	handler := m.Handler(nil)
	var wg sync.WaitGroup
	for i := 0; i < 10; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for j := 0; j < 20; j++ {
				m.Snapshot(true)
			}
		}()
	}
	for _, path := range []string{"/api/status", "/api/login", "/api/reconnect"} {
		method := "GET"
		if path == "/api/reconnect" {
			method = "POST"
		}
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, httptest.NewRequest(method, "http://127.0.0.1"+path, nil))
		var status LoginStatus
		if err := json.Unmarshal(response.Body.Bytes(), &status); err != nil {
			t.Fatal(err)
		}
		if response.Code != 200 || response.Header().Get("Cache-Control") != "no-store" {
			t.Fatal(response)
		}
		if (status.QRPNG != "") != (path == "/api/login") {
			t.Fatal("Incorrect QR exposure", path)
		}
	}
	response := httptest.NewRecorder()
	handler.ServeHTTP(response, httptest.NewRequest("POST", "http://127.0.0.1/api/send", nil))
	if response.Code != 503 {
		t.Fatal("Offline operation was not blocked")
	}
	response = httptest.NewRecorder()
	handler.ServeHTTP(response, httptest.NewRequest("GET", "http://127.0.0.1/api/reconnect", nil))
	if response.Code != 405 {
		t.Fatal("Reconnect must require POST")
	}
	response = httptest.NewRecorder()
	handler.ServeHTTP(response, httptest.NewRequest("GET", "http://127.0.0.1/login", nil))
	if response.Code != 200 || !bytes.Contains(response.Body.Bytes(), []byte("/api/login")) {
		t.Fatal("Login page unavailable")
	}
	response = httptest.NewRecorder()
	handler.ServeHTTP(response, httptest.NewRequest("GET", "http://untrusted.example/api/login", nil))
	if response.Code != 421 {
		t.Fatal("Untrusted Host accepted")
	}
	response = httptest.NewRecorder()
	request := httptest.NewRequest("GET", "http://127.0.0.1/api/login", nil)
	request.Header.Set("Origin", "https://untrusted.example")
	handler.ServeHTTP(response, request)
	if response.Code != 403 {
		t.Fatal("Untrusted Origin accepted")
	}
	wg.Wait()
}

func TestSessionWorkerStopsOnCancellation(t *testing.T) {
	client := &fakeSession{}
	m := NewSessionManager(func(bool) (sessionClient, error) { return client, nil })
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { m.Run(ctx); close(done) }()
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("Worker did not stop")
	}
	if client.IsConnected() {
		t.Fatal("Client left connected")
	}
}

func TestSessionTransientServerErrorRetries(t *testing.T) {
	now := time.Now()
	client := &fakeSession{saved: true}
	m := NewSessionManager(func(bool) (sessionClient, error) { return client, nil })
	m.now = func() time.Time { return now }
	m.step(context.Background())
	m.handleEvent(sessionEvent{client, "transient"})
	now = m.next
	m.step(context.Background())
	m.step(context.Background())
	if client.connects != 2 || m.Snapshot(false).State != "connected" {
		t.Fatal("Transient error did not recover")
	}
}
