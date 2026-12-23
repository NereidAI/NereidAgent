// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

// Package model is an OpenAI-compatible client with no vendor specifics.
package model

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"time"
)

// ToolCall is a single tool invocation requested by the model.
type ToolCall struct {
	ID       string `json:"id"`
	Type     string `json:"type"`
	Function struct {
		Name      string `json:"name"`
		Arguments string `json:"arguments"`
	} `json:"function"`
}

// Message is a chat message, including tool results.
type Message struct {
	Role       string     `json:"role"`
	Content    string     `json:"content,omitempty"`
	ToolCalls  []ToolCall `json:"tool_calls,omitempty"`
	ToolCallID string     `json:"tool_call_id,omitempty"`
}

// ToolDef is an OpenAI tool definition.
type ToolDef struct {
	Type     string `json:"type"`
	Name     string `json:"name"`
	Function struct {
		Name        string `json:"name"`
		Description string `json:"description"`
		Parameters  any    `json:"parameters"`
	} `json:"function"`
}

// ChatRequest is a /v1/chat/completions request.
type ChatRequest struct {
	Model    string    `json:"model"`
	Messages []Message `json:"messages"`
	Tools    []ToolDef `json:"tools,omitempty"`
	Stream   bool      `json:"stream,omitempty"`
	TimeoutS int       `json:"-"`
}

// ChatResponse is a /v1/chat/completions response.
type ChatResponse struct {
	Choices []struct {
		Message Message `json:"message"`
	} `json:"choices"`
}

// Client is an OpenAI-compatible HTTP client.
type Client struct {
	baseURL string
	model   string
	timeout time.Duration
	hc      *http.Client
}

// New creates a Client. baseURL is the OpenAI-compatible base URL
// (e.g. <openai-compatible base url>), model is the model name,
// timeoutS is the per-request timeout in seconds.
func New(baseURL, model string, timeoutS int) *Client {
	if timeoutS <= 0 {
		timeoutS = 30
	}
	return &Client{
		baseURL: baseURL,
		model:   model,
		timeout: time.Duration(timeoutS) * time.Second,
		hc:      &http.Client{Timeout: time.Duration(timeoutS) * time.Second},
	}
}

// Chat sends a chat-completions request and returns the first choice.
func (c *Client) Chat(messages []Message, tools []ToolDef) (*ChatResponse, error) {
	reqBody := ChatRequest{
		Model:    c.model,
		Messages: messages,
		Tools:    tools,
	}
	b, err := json.Marshal(reqBody)
	if err != nil {
		return nil, fmt.Errorf("marshal chat request: %w", err)
	}
	req, err := http.NewRequest(http.MethodPost, c.baseURL+"/v1/chat/completions", bytes.NewReader(b))
	if err != nil {
		return nil, fmt.Errorf("build chat request: %w", err)
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.hc.Do(req)
	if err != nil {
		return nil, fmt.Errorf("chat request: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("chat endpoint returned status %d", resp.StatusCode)
	}
	var out ChatResponse
	if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
		return nil, fmt.Errorf("decode chat response: %w", err)
	}
	return &out, nil
}
