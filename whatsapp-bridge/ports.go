package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"syscall"
	"time"
)

// Keep the socket open between selection and serving: checking then closing a
// probe socket would allow another process to claim the supposedly free port.
func listenAvailable(port int) (net.Listener, error) {
	if port < 0 || port > 65535 {
		return nil, fmt.Errorf("port must be 0..65535")
	}
	listener, err := net.Listen("tcp4", fmt.Sprintf("127.0.0.1:%d", port))
	if err != nil && errors.Is(err, syscall.EADDRINUSE) && port != 0 {
		return net.Listen("tcp4", "127.0.0.1:0")
	}
	return listener, err
}

type bridgeEndpoint struct {
	URL string `json:"url"`
	PID int    `json:"pid"`
}

func publishBridgeEndpoint(path string, value bridgeEndpoint) error {
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return err
	}
	file, err := os.CreateTemp(filepath.Dir(path), ".bridge-*.json")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	if err = json.NewEncoder(file).Encode(value); err != nil {
		file.Close()
		return err
	}
	if err = file.Close(); err != nil {
		return err
	}
	return os.Rename(file.Name(), path)
}

func startRESTServer(manager *SessionManager, store *MessageStore, preferredPort int, endpointPath string) (*http.Server, int, func(), error) {
	listener, err := listenAvailable(preferredPort)
	if err != nil {
		return nil, 0, nil, err
	}
	port := listener.Addr().(*net.TCPAddr).Port
	endpoint := bridgeEndpoint{URL: fmt.Sprintf("http://127.0.0.1:%d/api", port), PID: os.Getpid()}
	if err = publishBridgeEndpoint(endpointPath, endpoint); err != nil {
		listener.Close()
		return nil, 0, nil, err
	}
	server := &http.Server{Handler: manager.Handler(store), ReadHeaderTimeout: 10 * time.Second}
	cleanup := func() {
		server.Close()
		data, err := os.ReadFile(endpointPath)
		var current bridgeEndpoint
		if err == nil && json.Unmarshal(data, &current) == nil && current == endpoint {
			os.Remove(endpointPath)
		}
	}
	go func() {
		if err := server.Serve(listener); err != nil && !errors.Is(err, http.ErrServerClosed) {
			fmt.Fprintf(os.Stderr, "REST API server error: %v\n", err)
		}
	}()
	return server, port, cleanup, nil
}
