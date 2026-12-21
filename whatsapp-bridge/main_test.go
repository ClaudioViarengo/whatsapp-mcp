package main

import (
	"database/sql"
	"encoding/json"
	"go.mau.fi/whatsmeow"
	waProto "go.mau.fi/whatsmeow/binary/proto"
	waStore "go.mau.fi/whatsmeow/store"
	"google.golang.org/protobuf/proto"
	"net/http/httptest"
	"strings"
	"testing"
)

func testMessageStore(t *testing.T) *MessageStore {
	t.Helper()
	db, err := sql.Open("sqlite3", ":memory:")
	if err != nil {
		t.Fatal(err)
	}
	db.SetMaxOpenConns(1)
	t.Cleanup(func() { db.Close() })
	_, err = db.Exec(`CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT,
 is_from_me BOOLEAN, media_type TEXT, filename TEXT, PRIMARY KEY(id, chat_jid));
 INSERT INTO messages VALUES ('same', '111@s.whatsapp.net', '111', 'Hello', 0, '', '');
 INSERT INTO messages VALUES ('same', '333@g.us', '222', 'Document', 0, 'document', 'quote.pdf');
 INSERT INTO messages VALUES ('own', '333@g.us', '999', 'My message', 1, '', '');`)
	if err != nil {
		t.Fatal(err)
	}
	return &MessageStore{db: db}
}

func TestQuotedReplyUsesChatAndMessageID(t *testing.T) {
	store := testMessageStore(t)
	for _, test := range []struct{ chat, id, participant string }{
		{"111@s.whatsapp.net", "same", "111@s.whatsapp.net"},
		{"333@g.us", "same", "222@s.whatsapp.net"},
		{"333@g.us", "own", "999@s.whatsapp.net"},
	} {
		t.Run(test.chat+test.id, func(t *testing.T) {
			msg, err := buildQuotedReply(store, "999@s.whatsapp.net", ReplyMessageRequest{
				ChatJID: test.chat, MessageID: test.id, Message: "Reply"})
			if err != nil {
				t.Fatal(err)
			}
			text := msg.GetExtendedTextMessage()
			context := text.GetContextInfo()
			if text.GetText() != "Reply" || context.GetStanzaID() != test.id ||
				context.GetParticipant() != test.participant || context.GetRemoteJID() != test.chat {
				t.Fatalf("Incorrect reply context: %v", msg)
			}
			if test.chat == "333@g.us" && test.id == "same" &&
				context.GetQuotedMessage().GetDocumentMessage().GetFileName() != "quote.pdf" {
				t.Fatal("Missing quoted document")
			}
		})
	}
	_, err := buildQuotedReply(store, "999@s.whatsapp.net", ReplyMessageRequest{ChatJID: "wrong@g.us", MessageID: "same"})
	if err != sql.ErrNoRows {
		t.Fatalf("Expected missing message, got %v", err)
	}
}

func TestRESTStatusAndReplyValidation(t *testing.T) {
	client := whatsmeow.NewClient(&waStore.Device{}, nil)
	handler := newRESTHandler(client, testMessageStore(t))
	response := httptest.NewRecorder()
	handler.ServeHTTP(response, httptest.NewRequest("GET", "/api/status", nil))
	var status map[string]bool
	if err := json.Unmarshal(response.Body.Bytes(), &status); err != nil {
		t.Fatal(err)
	}
	if response.Code != 200 || status["connected"] || status["logged_in"] {
		t.Fatal(status)
	}
	for _, test := range []struct {
		method, path, body string
		code               int
	}{
		{"POST", "/api/status", "", 405},
		{"GET", "/api/reply", "", 405},
		{"POST", "/api/reply", "{", 400},
		{"POST", "/api/reply", `{"chat_jid":"invalid","message_id":"same","message":"Reply"}`, 400},
		{"POST", "/api/reply", `{"chat_jid":"333@g.us","message_id":"same","message":" "}`, 400},
		{"POST", "/api/reply", `{"chat_jid":"333@g.us","message_id":"same","message":"Reply"}`, 503},
	} {
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, httptest.NewRequest(test.method, test.path, strings.NewReader(test.body)))
		if response.Code != test.code {
			t.Fatalf("%s %s: got %d, want %d", test.method, test.path, response.Code, test.code)
		}
	}
}

func TestStoreInitializationIsRepeatable(t *testing.T) {
	t.Chdir(t.TempDir())
	for i := 0; i < 2; i++ {
		store, err := NewMessageStore()
		if err != nil {
			t.Fatal(err)
		}
		var count int
		err = store.db.QueryRow("SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name IN ('messages_chat_time', 'messages_time')").Scan(&count)
		store.Close()
		if err != nil || count != 2 {
			t.Fatalf("Indexes unavailable: %d %v", count, err)
		}
	}
}

func TestMediaCaptionsAreSearchable(t *testing.T) {
	messages := []*waProto.Message{
		{ImageMessage: &waProto.ImageMessage{Caption: proto.String("caption")}},
		{VideoMessage: &waProto.VideoMessage{Caption: proto.String("caption")}},
		{DocumentMessage: &waProto.DocumentMessage{Caption: proto.String("caption")}},
	}
	for _, message := range messages {
		if extractTextContent(message) != "caption" {
			t.Fatal("Missing caption")
		}
	}
	if extractTextContent(nil) != "" {
		t.Fatal("Unexpected text")
	}
}
