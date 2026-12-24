// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

package tools

import (
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/nereidai/nereidagent/internal/confirm"
	"github.com/nereidai/nereidagent/internal/edgex"
)

func TestInvokeWriteRequiresConfirmation(t *testing.T) {
	var writes int
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		writes++
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()
	p := &NativeProvider{Gateway: edgex.New(srv.URL, srv.URL), Confirm: confirm.New()}

	res, err := p.Call("invoke_device", map[string]any{
		"device_id": "dev1", "function": "WriteInt16Value", "args": map[string]any{"value": 42},
	})
	if err != nil {
		t.Fatalf("Call: %v", err)
	}
	m, ok := res.(map[string]any)
	if !ok || m["confirmation_required"] != true {
		t.Fatalf("expected confirmation_required, got %v", res)
	}
	if writes != 0 {
		t.Fatalf("write should not happen before confirmation, writes=%d", writes)
	}
	token, _ := m["confirm_token"].(string)
	if _, err := p.Call("invoke_device", map[string]any{
		"device_id": "dev1", "function": "WriteInt16Value", "args": map[string]any{"value": 42}, "confirm_token": token,
	}); err != nil {
		t.Fatalf("confirmed Call: %v", err)
	}
	if writes != 1 {
		t.Fatalf("expected 1 write after confirmation, got %d", writes)
	}
	if _, err := p.Call("invoke_device", map[string]any{
		"device_id": "dev1", "function": "WriteInt16Value", "args": map[string]any{"value": 42}, "confirm_token": token,
	}); err == nil {
		t.Fatal("token reuse should fail")
	}
}
