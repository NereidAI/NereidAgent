// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

// Package mcpclient is a stdio JSON-RPC adapter to a Device Connect
// MCP bridge (Python). It sits behind the same ToolProvider interface
// as the native tools implementation.
package mcpclient

import (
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

// New starts the bridge command. The bridge is a Python Device Connect
// MCP server (stdio).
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

// Initialize performs the MCP initialize handshake.
func (c *Client) Initialize() error {
	_, err := c.call("initialize", map[string]any{
		"protocolVersion": "2025-03-26",
		"capabilities":    map[string]any{},
		"clientInfo":      map[string]any{"name": "nereid-agent", "version": "0.0.0-dev"},
	})
	return err
}

// Call invokes a tool on the bridge via JSON-RPC tools/call.
func (c *Client) Call(name string, args map[string]any) (any, error) {
	return c.call("tools/call", map[string]any{"name": name, "arguments": args})
}

// ListTools lists available tools via JSON-RPC tools/list.
func (c *Client) ListTools() (any, error) {
	return c.call("tools/list", map[string]any{})
}

// call sends one JSON-RPC request and reads one response.
func (c *Client) call(method string, params map[string]any) (any, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.next++
	req := map[string]any{
		"jsonrpc": "2.0",
		"id":      c.next,
		"method":  method,
		"params":  params,
	}
	if err := c.enc.Encode(req); err != nil {
		return nil, fmt.Errorf("encode request: %w", err)
	}
	var resp map[string]any
	if err := c.dec.Decode(&resp); err != nil {
		return nil, fmt.Errorf("decode response: %w", err)
	}
	if errVal, ok := resp["error"]; ok {
		return nil, fmt.Errorf("bridge error: %v", errVal)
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

// Provider adapts Client to the tools.ToolProvider interface.
type Provider struct {
	Client *Client
}

// Call dispatches a meta-tool call through the MCP bridge.
func (p *Provider) Call(name string, args map[string]any) (any, error) {
	return p.Client.Call(name, args)
}
