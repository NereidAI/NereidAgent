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

func TestGatewayRead(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"value": 42})
	}))
	defer srv.Close()
	gw := New(srv.URL, "")
	if _, err := gw.Read("dev1", "cmd"); err != nil {
		t.Fatalf("Read: %v", err)
	}
}
