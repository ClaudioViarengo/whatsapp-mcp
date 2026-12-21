package main

import (
	"encoding/json"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"testing"
)

func TestBusyPortFallsBackWithoutReleasingReservation(t *testing.T) {
	occupied, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer occupied.Close()
	preferred := occupied.Addr().(*net.TCPAddr).Port
	selected, err := listenAvailable(preferred)
	if err != nil {
		t.Fatal(err)
	}
	defer selected.Close()
	if selected.Addr().(*net.TCPAddr).Port == preferred {
		t.Fatal("Busy port was reused")
	}
	conflict, err := net.Listen("tcp4", selected.Addr().String())
	if err == nil {
		conflict.Close()
		t.Fatal("Selected port was not reserved")
	}
	connection, err := net.Dial("tcp4", occupied.Addr().String())
	if err != nil {
		t.Fatal("Existing listener was disturbed", err)
	}
	connection.Close()
}

func TestAutomaticBridgeEndpointPublicationAndCleanup(t *testing.T) {
	path := filepath.Join(t.TempDir(), "runtime", "bridge.json")
	manager := NewSessionManager(nil)
	_, port, cleanup, err := startRESTServer(manager, nil, 0, path)
	if err != nil {
		t.Fatal(err)
	}
	defer cleanup()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var endpoint bridgeEndpoint
	if err = json.Unmarshal(data, &endpoint); err != nil {
		t.Fatal(err)
	}
	if port == 0 || endpoint.PID != os.Getpid() {
		t.Fatal(endpoint)
	}
	response, err := http.Get(endpoint.URL + "/status")
	if err != nil {
		t.Fatal(err)
	}
	response.Body.Close()
	if response.StatusCode != 200 {
		t.Fatal(response.StatusCode)
	}
	cleanup()
	if _, err = os.Stat(path); !os.IsNotExist(err) {
		t.Fatal("Endpoint file left after shutdown")
	}
}

func TestBridgeStartupFailsOnUnwritableEndpointPath(t *testing.T) {
	directory := t.TempDir()
	blocker := filepath.Join(directory, "file")
	if err := os.WriteFile(blocker, []byte("not a directory"), 0600); err != nil {
		t.Fatal(err)
	}
	_, _, _, err := startRESTServer(NewSessionManager(nil), nil, 0, filepath.Join(blocker, "bridge.json"))
	if err == nil {
		t.Fatal("Missing endpoint publication failure")
	}
}

func TestBridgePortRangeValidation(t *testing.T) {
	for _, port := range []int{-1, 65536} {
		listener, err := listenAvailable(port)
		if err == nil {
			listener.Close()
			t.Fatal("Invalid port accepted")
		}
	}
}
