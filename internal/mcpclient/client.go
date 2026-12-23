// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

// Package mcpclient is a stdio JSON-RPC adapter to a Device Connect
// MCP bridge (Python). It sits behind the same ToolProvider interface
// as the native tools implementation.
package mcpclient

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os/exec"
	"sync"
)

// Client wraps a Device Connect MCP bridge process.
type Client struct {
	cmd  *exec.Cmd
	enc  *json.Encoder
	dec  *json.Decoder
	mu   sync.Mutex
	next int
}

// New starts the bridge command and initializes the JSON-RPC session.
// The bridge is a Python Device Connect MCP server (stdio).
func New(command string, args ...string) (*Client, error) {
	cmd := exec.Command(command, args...) //nolint:gosec
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return nil, fmt.Errorf("stdin pipe: %w", err)
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return nil, fmt.Errorf("stdout pipe: %w", err)
	}
	if err := cmd.Start(); err != nil {
		return nil, fmt.Errorf("start bridge: %w", err)
	}
	return &Client{cmd: cmd, enc: json.NewEncoder(stdin), dec: json.NewDecoder(stdout)}, nil
}

// Call invokes a tool on the bridge via JSON-RPC tools/call.
func (c *Client) Call(name string, args map[string]any) (any, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.next++
	req := map[string]any{
		"jsonrpc": "2.0",
		"id":      c.next,
		"method":  "tools/call",
		"params":  map[string]any{"name": name, "arguments": args},
	}
	if err := c.enc.Encode(req); err != nil {
		return nil, fmt.Errorf("encode request: %w", err)
	}
	var resp map[string]any
	if err := c.dec.Decode(&resp); err != nil {
		return nil, fmt.Errorf("decode response: %w", err)
	}
	if err, ok := resp["error"]; ok {
		return nil, fmt.Errorf("bridge error: %v", err)
	}
	return resp["result"], nil
}

// Close terminates the bridge process.
func (c *Client) Close() error {
	if c.cmd.Process != nil {
		return c.cmd.Process.Kill()
	}
	return nil
}

// _ keeps bufio import for future framing helpers.
var _ = bufio.NewReader
