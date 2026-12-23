// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

// Package tools defines the four Device Connect meta-tools and the
// ToolProvider interface shared by native and MCP implementations.
package tools

import (
	"encoding/json"
	"fmt"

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
		{Name: "invoke_device", Description: "Invoke a device function", Parameters: map[string]any{"type": "object", "properties": map[string]any{"device_id": map[string]any{"type": "string"}, "function": map[string]any{"type": "string"}, "args": map[string]any{"type": "object"}}}},
	}
}

// NativeProvider implements the four meta-tools natively against EdgeX.
type NativeProvider struct {
	Gateway *edgex.Gateway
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
		return nil, fmt.Errorf("invoke_device: requires confirmation for physical writes")
	default:
		return nil, fmt.Errorf("unknown tool %q", name)
	}
}

// MarshalArgs encodes tool arguments to JSON.
func MarshalArgs(args map[string]any) (string, error) {
	b, err := json.Marshal(args)
	if err != nil {
		return "", fmt.Errorf("marshal args: %w", err)
	}
	return string(b), nil
}
