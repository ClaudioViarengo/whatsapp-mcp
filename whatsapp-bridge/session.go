package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net"
	"net/http"
	"sync"
	"sync/atomic"
	"time"

	"go.mau.fi/whatsmeow"
	"rsc.io/qr"
)

// A single worker owns connection attempts, QR lifetimes and client replacement.
// HTTP readers only see snapshots; concurrent MCP requests never create new sessions.
type sessionClient interface {
	IsConnected() bool
	IsLoggedIn() bool
	HasSession() bool
	Connect() error
	Disconnect()
	GetQRChannel(context.Context) (<-chan whatsmeow.QRChannelItem, error)
	Native() *whatsmeow.Client
}

type liveSession struct {
	*whatsmeow.Client
	paired atomic.Bool
}

func (s *liveSession) HasSession() bool          { return s.paired.Load() }
func (s *liveSession) Native() *whatsmeow.Client { return s.Client }

type LoginStatus struct {
	State         string     `json:"state"`
	Connected     bool       `json:"connected"`
	LoggedIn      bool       `json:"logged_in"`
	LoginRequired bool       `json:"login_required"`
	QRAvailable   bool       `json:"qr_available"`
	QRExpiresAt   *time.Time `json:"qr_expires_at,omitempty"`
	QRPNG         string     `json:"qr_png_base64,omitempty"`
	NextRetryAt   *time.Time `json:"next_retry_at,omitempty"`
	Message       string     `json:"message"`
}

type sessionEvent struct {
	client sessionClient
	kind   string
}
type SessionManager struct {
	mu      sync.RWMutex
	client  sessionClient
	status  LoginStatus
	factory func(bool) (sessionClient, error)
	events  chan sessionEvent
	wake    chan struct{}
	now     func() time.Time
	onQR    func(string)
	// Worker-owned fields.
	qr       <-chan whatsmeow.QRChannelItem
	cancelQR context.CancelFunc
	next     time.Time
	deadline time.Time
	failures int
	fresh    bool
	blocked  bool
}

func NewSessionManager(factory func(bool) (sessionClient, error)) *SessionManager {
	return &SessionManager{factory: factory, events: make(chan sessionEvent, 32), wake: make(chan struct{}, 1), now: time.Now,
		status: LoginStatus{State: "starting", Message: "Starting WhatsApp connection"}}
}
func (m *SessionManager) Current() sessionClient    { m.mu.RLock(); defer m.mu.RUnlock(); return m.client }
func (m *SessionManager) update(status LoginStatus) { m.mu.Lock(); m.status = status; m.mu.Unlock() }
func (m *SessionManager) Snapshot(includeQR bool) LoginStatus {
	m.mu.RLock()
	status, client := m.status, m.client
	m.mu.RUnlock()
	if client != nil {
		status.Connected, status.LoggedIn = client.IsConnected(), client.IsLoggedIn()
		if status.Connected && status.LoggedIn {
			return LoginStatus{State: "connected", Connected: true, LoggedIn: true, Message: "WhatsApp is connected"}
		}
	}
	if status.QRExpiresAt != nil && !m.now().Before(*status.QRExpiresAt) {
		status.QRPNG = ""
		status.QRAvailable = false
		status.QRExpiresAt = nil
	}
	if status.State == "connected" && !(status.Connected && status.LoggedIn) {
		status.State = "reconnecting"
		status.Message = "Connection lost; recovery is automatic"
	}
	if !includeQR {
		status.QRPNG = ""
	}
	return status
}
func (m *SessionManager) Notify(client sessionClient, kind string) {
	// Do not block a whatsmeow event handler while Disconnect waits on that handler.
	select {
	case m.events <- sessionEvent{client, kind}:
	default:
	}
}
func (m *SessionManager) Wake() {
	select {
	case m.wake <- struct{}{}:
	default:
	}
}
func (m *SessionManager) stopQR() {
	if m.cancelQR != nil {
		m.cancelQR()
		m.cancelQR = nil
	}
	m.qr = nil
}
func (m *SessionManager) retry(message string) {
	m.stopQR()
	if c := m.Current(); c != nil {
		c.Disconnect()
		// Discard unpaired clients: cancelled QR handlers must never affect a new attempt.
		if !c.HasSession() {
			m.fresh = true
		}
	}
	delay := 2 * time.Second
	for i := 0; i < m.failures && delay < time.Minute; i++ {
		delay *= 2
	}
	if delay > time.Minute {
		delay = time.Minute
	}
	m.failures++
	m.next = m.now().Add(delay)
	m.deadline = time.Time{}
	required := m.fresh
	if c := m.Current(); c != nil {
		required = required || !c.HasSession()
	}
	nextRetry := m.next
	m.update(LoginStatus{State: "reconnecting", LoginRequired: required, NextRetryAt: &nextRetry, Message: message})
}
func (m *SessionManager) handleEvent(event sessionEvent) {
	if event.client != m.Current() {
		return
	}
	switch event.kind {
	case "logged_out":
		m.fresh = true
		m.blocked = false
		m.retry("Session expired or unlinked. Preparing a new QR code")
	case "transient":
		m.retry("WhatsApp service is temporarily unavailable; retrying automatically")
	case "blocked":
		m.blocked = true
		m.stopQR()
		event.client.Disconnect()
		m.update(LoginStatus{State: "action_required", Message: "WhatsApp rejected this connection. Check bridge logs for an outdated client, account restriction or another active instance"})
	}
}
func (m *SessionManager) handleQR(item whatsmeow.QRChannelItem) {
	switch item.Event {
	case "code":
		code, err := qr.Encode(item.Code, qr.M)
		if err != nil {
			m.retry("Could not render login QR; retrying")
			return
		}
		expires := m.now().Add(item.Timeout)
		m.update(LoginStatus{State: "awaiting_scan", LoginRequired: true, QRAvailable: true, QRExpiresAt: &expires,
			QRPNG: base64.StdEncoding.EncodeToString(code.PNG()), Message: "Open WhatsApp on your phone, select Linked devices, and scan this QR code"})
		if m.onQR != nil {
			m.onQR(item.Code)
		}
	case "success":
		m.stopQR()
		m.deadline = m.now().Add(30 * time.Second)
		m.update(LoginStatus{State: "connecting", Message: "Device paired. Completing the connection"})
	case "err-client-outdated":
		m.blocked = true
		m.stopQR()
		m.update(LoginStatus{State: "action_required", Message: "Update the WhatsApp bridge before pairing"})
	case "err-scanned-without-multidevice":
		// The channel remains open; let WhatsApp issue the next QR.
	default:
		m.retry("Pairing did not complete. Preparing a new QR code")
	}
}
func (m *SessionManager) step(ctx context.Context) {
	if ctx.Err() != nil {
		return
	}
	if m.blocked {
		return
	}
	now := m.now()
	c := m.Current()
	if c != nil && !m.fresh && c.IsConnected() && c.IsLoggedIn() {
		m.failures = 0
		m.deadline = time.Time{}
		m.stopQR()
		m.update(LoginStatus{State: "connected", Connected: true, LoggedIn: true, Message: "WhatsApp is connected"})
		return
	}
	if !m.deadline.IsZero() {
		if now.Before(m.deadline) {
			return
		}
		m.retry("Connection or pairing timed out; retrying automatically")
		return
	}
	if now.Before(m.next) {
		return
	}
	if c == nil || m.fresh {
		var err error
		c, err = m.factory(m.fresh)
		if err != nil {
			m.retry("Unable to open the WhatsApp session store; retrying")
			return
		}
		m.mu.Lock()
		m.client = c
		m.mu.Unlock()
		m.fresh = false
	}
	m.update(LoginStatus{State: "connecting", LoginRequired: !c.HasSession(), Message: "Connecting to WhatsApp"})
	m.deadline = now.Add(30 * time.Second)
	if !c.HasSession() {
		qrCtx, cancel := context.WithCancel(ctx)
		m.cancelQR = cancel
		var err error
		m.qr, err = c.GetQRChannel(qrCtx)
		if err != nil {
			m.retry("Cannot start pairing; retrying automatically")
			return
		}
		m.deadline = now.Add(3 * time.Minute)
	}
	if err := c.Connect(); err != nil {
		m.retry("WhatsApp is unreachable; retrying automatically")
	}
}
func (m *SessionManager) Run(ctx context.Context) {
	ticker := time.NewTicker(time.Second)
	defer ticker.Stop()
	defer func() {
		m.stopQR()
		if c := m.Current(); c != nil {
			c.Disconnect()
		}
	}()
	m.step(ctx)
	for {
		select {
		case <-ctx.Done():
			return
		case event := <-m.events:
			m.handleEvent(event)
		case item, ok := <-m.qr:
			if ok {
				m.handleQR(item)
			} else {
				m.qr = nil
				m.retry("Login channel closed; retrying")
			}
		case <-m.wake: // Requests wake the worker without bypassing backoff or resetting a valid QR.
		case <-ticker.C:
		}
		m.step(ctx)
	}
}

func (m *SessionManager) Handler(store *MessageStore) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// The internal login API is local-only, including protection against DNS rebinding.
		host := r.Host
		if parsed, _, err := net.SplitHostPort(host); err == nil {
			host = parsed
		}
		if host != "127.0.0.1" && host != "localhost" && host != "::1" {
			http.Error(w, "Invalid host", http.StatusMisdirectedRequest)
			return
		}
		if origin := r.Header.Get("Origin"); origin != "" && origin != "http://"+r.Host {
			http.Error(w, "Invalid origin", http.StatusForbidden)
			return
		}
		w.Header().Set("X-Frame-Options", "DENY")
		w.Header().Set("Referrer-Policy", "no-referrer")
		switch r.URL.Path {
		case "/api/status", "/api/login", "/api/reconnect":
			method := "GET"
			if r.URL.Path == "/api/reconnect" {
				method = "POST"
			}
			if r.Method != method {
				http.Error(w, "Method not allowed", 405)
				return
			}
			if method == "POST" {
				m.Wake()
			}
			w.Header().Set("Cache-Control", "no-store")
			w.Header().Set("Content-Type", "application/json")
			json.NewEncoder(w).Encode(m.Snapshot(r.URL.Path == "/api/login"))
		case "/login":
			if r.Method != "GET" {
				http.Error(w, "Method not allowed", 405)
				return
			}
			w.Header().Set("Cache-Control", "no-store")
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			w.Write([]byte(loginPage))
		default:
			c := m.Current()
			if c == nil || !c.IsConnected() || !c.IsLoggedIn() {
				m.Wake()
				w.Header().Set("Content-Type", "application/json")
				w.WriteHeader(http.StatusServiceUnavailable)
				json.NewEncoder(w).Encode(map[string]interface{}{"success": false, "error_code": "whatsapp_not_connected", "authentication": m.Snapshot(false), "login_tool": "get_login_qr"})
				return
			}
			newRESTHandler(c.Native(), store).ServeHTTP(w, r)
		}
	})
}

const loginPage = `<!doctype html><html lang="it"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Collega WhatsApp</title><style>body{font:18px system-ui;max-width:560px;margin:60px auto;padding:24px;background:#f5f7f6;color:#18352a}img{width:320px;max-width:100%;image-rendering:pixelated}p{line-height:1.6}</style>
<h1>Collega WhatsApp</h1><p>Apri WhatsApp sul telefono → Dispositivi collegati → Collega un dispositivo.</p><p id="status">Verifica della connessione…</p><img id="qr" hidden alt="QR per collegare WhatsApp"><p id="expiry"></p>
<script>const picture=document.getElementById('qr'),statusText=document.getElementById('status'),expiry=document.getElementById('expiry');let expires=0;
async function refresh(){try{const response=await fetch('/api/login',{cache:'no-store'});if(!response.ok)throw Error();const data=await response.json();statusText.textContent=data.message;expires=Date.parse(data.qr_expires_at)||0;picture.hidden=!data.qr_png_base64||expires<=Date.now();if(!picture.hidden)picture.src='data:image/png;base64,'+data.qr_png_base64;else picture.removeAttribute('src');expiry.textContent=expires?'Il codice viene aggiornato automaticamente.':'';}catch(e){statusText.textContent='Bridge non raggiungibile. Nuovo tentativo in corso…';picture.hidden=true;picture.removeAttribute('src');}finally{setTimeout(refresh,2000)}}setInterval(()=>{if(expires&&Date.now()>=expires){picture.hidden=true;picture.removeAttribute('src')}},500);refresh();</script></html>`
