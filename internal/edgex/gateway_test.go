// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

package edgex

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestGatewayListDevices(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/v3/device/all" {
			t.Fatalf("unexpected path %s", r.URL.Path)
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"devices": []any{map[string]any{"id": "d1", "name": "dev1"}}})
	}))
	defer srv.Close()
	gw := New("", srv.URL)
	devices, err := gw.ListDevices()
	if err != nil {
		t.Fatalf("ListDevices: %v", err)
	}
	if len(devices) != 1 || devices[0].Name != "dev1" {
		t.Fatalf("devices = %+v", devices)
	}
}

func TestGatewayGetCommands(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"deviceCoreCommand": map[string]any{
				"coreCommands": []any{map[string]any{"name": "WriteBoolValue"}},
			},
		})
	}))
	defer srv.Close()
	gw := New(srv.URL, "")
	cmds, err := gw.GetCommands("dev1")
	if err != nil {
		t.Fatalf("GetCommands: %v", err)
	}
	if len(cmds) != 1 || cmds[0].Name != "WriteBoolValue" {
		t.Fatalf("cmds = %+v", cmds)
	}
}

func TestGatewayReadAndWrite(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.Method == http.MethodPut {
			_ = json.NewEncoder(w).Encode(map[string]any{"status": "ok"})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"value": 42})
	}))
	defer srv.Close()
	gw := New(srv.URL, "")
	if _, err := gw.Read("dev1", "cmd"); err != nil {
		t.Fatalf("Read: %v", err)
	}
	if err := gw.Write("dev1", "cmd", 42); err != nil {
		t.Fatalf("Write: %v", err)
	}
}
