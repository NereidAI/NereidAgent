// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

// Package edgex implements the generic gateway device mapping to EdgeX
// core-command / core-metadata: list_devices, get_commands, read, write.
package edgex

import (
	"encoding/json"
	"fmt"
	"net/http"
	"strings"
	"time"
)

// Device is an EdgeX device.
type Device struct {
	ID         string `json:"id"`
	Name       string `json:"name"`
	DeviceType string `json:"deviceType,omitempty"`
	Location   string `json:"location,omitempty"`
}

// Command is a device command.
type Command struct {
	Name     string `json:"name"`
	Commands []any  `json:"commands,omitempty"`
}

// Gateway is a generic gateway client.
type Gateway struct {
	coreCommandURL  string
	coreMetadataURL string
	hc              *http.Client
}

// New creates a Gateway. Empty URLs select the EdgeX docker-network defaults.
func New(coreCommandURL, coreMetadataURL string) *Gateway {
	if coreCommandURL == "" {
		coreCommandURL = "http://edgex-core-command:59882"
	}
	if coreMetadataURL == "" {
		coreMetadataURL = "http://edgex-core-metadata:59869"
	}
	return &Gateway{
		coreCommandURL:  coreCommandURL,
		coreMetadataURL: coreMetadataURL,
		hc:              &http.Client{Timeout: 10 * time.Second},
	}
}

// ListDevices enumerates devices via core-metadata.
func (g *Gateway) ListDevices() ([]Device, error) {
	resp, err := g.hc.Get(g.coreMetadataURL + "/api/v3/devices?limit=100")
	if err != nil {
		return nil, fmt.Errorf("list devices: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("list devices: status %d", resp.StatusCode)
	}
	var out struct {
		Devices []Device `json:"devices"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
		return nil, fmt.Errorf("decode devices: %w", err)
	}
	return out.Devices, nil
}

// GetCommands enumerates commands for a device via core-metadata.
func (g *Gateway) GetCommands(deviceID string) ([]Command, error) {
	resp, err := g.hc.Get(g.coreMetadataURL + "/api/v3/devices/" + deviceID)
	if err != nil {
		return nil, fmt.Errorf("get device: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("get device: status %d", resp.StatusCode)
	}
	var device map[string]any
	if err := json.NewDecoder(resp.Body).Decode(&device); err != nil {
		return nil, fmt.Errorf("decode device: %w", err)
	}
	// Commands are derived from the device's profile resources; the generic
	// gateway exposes them as a named list. Dedicated mappings are a
	// second batch.
	cmds, _ := device["commands"].([]any)
	return []Command{{Name: "commands", Commands: cmds}}, nil
}

// Read reads a device/command value via core-command.
func (g *Gateway) Read(deviceName, command string) (any, error) {
	resp, err := g.hc.Get(g.coreCommandURL + "/api/v3/device/" + deviceName + "/" + command + "?returnEvent=true")
	if err != nil {
		return nil, fmt.Errorf("read %s/%s: %w", deviceName, command, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("read %s/%s: status %d", deviceName, command, resp.StatusCode)
	}
	var out any
	if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
		return nil, fmt.Errorf("decode read: %w", err)
	}
	return out, nil
}

// Write writes a device/command value via core-command.
func (g *Gateway) Write(deviceName, command string, value any) error {
	body, err := json.Marshal(map[string]any{"value": value})
	if err != nil {
		return fmt.Errorf("marshal write: %w", err)
	}
	resp, err := g.hc.Post(g.coreCommandURL+"/api/v3/trigger/device/"+deviceName+"/"+command, "application/json", strings.NewReader(string(body)))
	if err != nil {
		return fmt.Errorf("write %s/%s: %w", deviceName, command, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK && resp.StatusCode != http.StatusCreated {
		return fmt.Errorf("write %s/%s: status %d", deviceName, command, resp.StatusCode)
	}
	return nil
}
