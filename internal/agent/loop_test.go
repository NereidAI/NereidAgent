// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

package agent

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/nereidai/nereidagent/internal/confirm"
	"github.com/nereidai/nereidagent/internal/model"
)

type fakeProvider struct{}

func (fakeProvider) Call(name string, args map[string]any) (any, error) {
	return map[string]any{"tool": name, "args": args}, nil
}

func writeJSON(w http.ResponseWriter, v any) {
	_ = json.NewEncoder(w).Encode(v)
}

func toolCallResponse() map[string]any {
	return map[string]any{
		"choices": []any{
			map[string]any{
				"message": map[string]any{
					"role": "assistant",
					"tool_calls": []any{
						map[string]any{"id": "1", "type": "function", "function": map[string]any{"name": "list_devices", "arguments": "{}"}},
					},
				},
			},
		},
	}
}

func TestLoopToolCallRoundTrip(t *testing.T) {
	var calls int
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if calls == 1 {
			writeJSON(w, toolCallResponse())
			return
		}
		writeJSON(w, map[string]any{
			"choices": []any{map[string]any{"message": map[string]any{"role": "assistant", "content": "done"}}},
		})
	}))
	defer srv.Close()

	loop := New(model.New(srv.URL, "model", 5), fakeProvider{}, confirm.New(), 5)
	answer, err := loop.Run("list devices")
	if err != nil {
		t.Fatalf("Run: %v", err)
	}
	if answer != "done" {
		t.Fatalf("answer = %q, want done", answer)
	}
}

func TestLoopMaxSteps(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, toolCallResponse())
	}))
	defer srv.Close()
	loop := New(model.New(srv.URL, "model", 5), fakeProvider{}, confirm.New(), 1)
	if _, err := loop.Run("x"); err == nil {
		t.Fatal("expected max_steps error")
	}
}
