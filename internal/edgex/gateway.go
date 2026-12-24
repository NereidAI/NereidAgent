// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

// Package edgex implements the generic gateway device mapping to EdgeX
// core-command / core-metadata: list_devices, get_commands, read, write.
package edgex

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// Device is an EdgeX device.
type Device struct {
	ID          string `json:"id"`
	Name        string `json:"name"`
	ServiceName string `json:"serviceName,omitempty"`
	ProfileName string `json:"profileName,omitempty"`
}

// Command is a device core command.
type Command struct {
	Name string `json:"name"`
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
		coreMetadataURL = "http://edgex-core-metadata:59881"
	}
	return &Gateway{
		coreCommandURL:  coreCommandURL,
		coreMetadataURL: coreMetadataURL,
		hc:              &http.Client{Timeout: 10 * time.Second},
	}
}

// ListDevices enumerates devices via core-metadata GET /api/v3/device/all.
func (g *Gateway) ListDevices() ([]Device, error) {
	resp, err := g.hc.Get(g.coreMetadataURL + "/api/v3/device/all")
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

// GetCommands enumerates core commands for a device via core-command.
func (g *Gateway) GetCommands(deviceID string) ([]Command, error) {
	resp, err := g.hc.Get(g.coreCommandURL + "/api/v3/device/name/" + url.PathEscape(deviceID))
	if err != nil {
		return nil, fmt.Errorf("get commands: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("get commands: status %d", resp.StatusCode)
	}
	var out struct {
		DeviceCoreCommand struct {
			CoreCommands []struct {
				Name string `json:"name"`
			} `json:"coreCommands"`
		} `json:"deviceCoreCommand"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
		return nil, fmt.Errorf("decode commands: %w", err)
	}
	cmds := make([]Command, 0, len(out.DeviceCoreCommand.CoreCommands))
	for _, c := range out.DeviceCoreCommand.CoreCommands {
		cmds = append(cmds, Command{Name: c.Name})
	}
	return cmds, nil
}

// Read reads a device/command value via core-command GET.
func (g *Gateway) Read(deviceName, command string) (any, error) {
	resp, err := g.hc.Get(g.coreCommandURL + "/api/v3/device/name/" + url.PathEscape(deviceName) + "/" + url.PathEscape(command) + "?ds-returnevent=true")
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

// Write writes a device/command value via core-command PUT.
func (g *Gateway) Write(deviceName, command string, value any) error {
	body, err := json.Marshal(map[string]any{"value": value})
	if err != nil {
		return fmt.Errorf("marshal write: %w", err)
	}
	req, err := http.NewRequest(http.MethodPut, g.coreCommandURL+"/api/v3/device/name/"+url.PathEscape(deviceName)+"/"+url.PathEscape(command), strings.NewReader(string(body)))
	if err != nil {
		return fmt.Errorf("write %s/%s: %w", deviceName, command, err)
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := g.hc.Do(req)
	if err != nil {
		return fmt.Errorf("write %s/%s: %w", deviceName, command, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("write %s/%s: status %d", deviceName, command, resp.StatusCode)
	}
	return nil
}
