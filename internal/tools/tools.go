// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

// Package tools defines the four Device Connect meta-tools and the
// ToolProvider interface shared by native and MCP implementations.
package tools

import (
	"encoding/json"
	"fmt"

	"github.com/nereidai/nereidagent/internal/confirm"
	"github.com/nereidai/nereidagent/internal/edgex"
)

// ToolProvider executes a meta-tool by name.
type ToolProvider interface {
	Call(name string, args map[string]any) (any, error)
}

// ToolDef is a meta-tool definition for the model.
type ToolDef struct {
	Name        string
	Description string
	Parameters  any
}

// MetaTools returns the constant four-tool surface.
func MetaTools() []ToolDef {
	return []ToolDef{
		{Name: "describe_fleet", Description: "Describe the fleet", Parameters: map[string]any{"type": "object"}},
		{Name: "list_devices", Description: "List devices, optionally filtered by device_type and location", Parameters: map[string]any{"type": "object", "properties": map[string]any{"device_type": map[string]any{"type": "string"}, "location": map[string]any{"type": "string"}}}},
		{Name: "get_device_functions", Description: "Get functions for a device", Parameters: map[string]any{"type": "object", "properties": map[string]any{"device_id": map[string]any{"type": "string"}}}},
		{Name: "invoke_device", Description: "Invoke a device function. Physical writes require a confirmation token", Parameters: map[string]any{"type": "object", "properties": map[string]any{"device_id": map[string]any{"type": "string"}, "function": map[string]any{"type": "string"}, "args": map[string]any{"type": "object"}, "confirm_token": map[string]any{"type": "string"}}}},
	}
}

// NativeProvider implements the four meta-tools natively against EdgeX.
type NativeProvider struct {
	Gateway *edgex.Gateway
	Confirm *confirm.Manager
}

// Call dispatches a meta-tool call.
func (p *NativeProvider) Call(name string, args map[string]any) (any, error) {
	switch name {
	case "describe_fleet":
		devices, err := p.Gateway.ListDevices()
		if err != nil {
			return nil, err
		}
		return map[string]any{"fleet": "generic-gateway", "devices": devices}, nil
	case "list_devices":
		devices, err := p.Gateway.ListDevices()
		if err != nil {
			return nil, err
		}
		return devices, nil
	case "get_device_functions":
		id, _ := args["device_id"].(string)
		cmds, err := p.Gateway.GetCommands(id)
		if err != nil {
			return nil, err
		}
		return map[string]any{"device_id": id, "functions": cmds}, nil
	case "invoke_device":
		return p.invokeDevice(args)
	default:
		return nil, fmt.Errorf("unknown tool %q", name)
	}
}

func (p *NativeProvider) invokeDevice(args map[string]any) (any, error) {
	device, _ := args["device_id"].(string)
	function, _ := args["function"].(string)
	nested, _ := args["args"].(map[string]any)
	if nested == nil {
		nested = map[string]any{}
	}
	switch function {
	case "read":
		val, err := p.Gateway.Read(device, "read")
		if err != nil {
			return nil, err
		}
		return val, nil
	default:
		// Any other function is a physical write to a real EdgeX command
		// (e.g. WriteInt16Value): first call issues a confirmation token.
		if token, ok := args["confirm_token"].(string); ok && token != "" {
			return p.confirmWrite(token, device, nested, function)
		}
		value := nested["value"]
		token := p.Confirm.IssueFor(device, function, value)
		p.Confirm.Audit(fmt.Sprintf("invoke_device write pending device=%s token=%s", device, token))
		return map[string]any{
			"confirmation_required": true,
			"confirm_token":         token,
			"device_id":             device,
			"function":              function,
		}, nil
	}
}

// ConfirmWrite consumes a confirmation token and performs the write.
func (p *NativeProvider) confirmWrite(token, device string, nested map[string]any, command string) (any, error) {
	pending, ok := p.Confirm.Confirm(token)
	if !ok {
		return nil, fmt.Errorf("invalid or expired confirmation token")
	}
	value := nested["value"]
	if value == nil {
		value = pending.Value
	}
	if err := p.Gateway.Write(device, command, value); err != nil {
		return nil, err
	}
	p.Confirm.Audit(fmt.Sprintf("invoke_device write confirmed device=%s", device))
	return map[string]any{"written": true, "device_id": device}, nil
}

// MarshalArgs encodes tool arguments to JSON.
func MarshalArgs(args map[string]any) (string, error) {
	b, err := json.Marshal(args)
	if err != nil {
		return "", fmt.Errorf("marshal args: %w", err)
	}
	return string(b), nil
}
