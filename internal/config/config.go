// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

// Package config defines custom configuration structures for NereidAgent.
package config

// ModelConfig holds the OpenAI-compatible model endpoint contract.
// Only BaseURL, Model, Protocol, ToolCalling, timeout and max steps are
// carried; no vLLM or llama.cpp-specific internals.
type ModelConfig struct {
	BaseURL     string
	Model       string
	Protocol    string
	ToolCalling bool
	TimeoutS    int
	MaxSteps    int
}

// NereidAgentConfig holds NereidAgent configuration.
type NereidAgentConfig struct {
	Model ModelConfig
	// CoreCommandURL is the base URL of the EdgeX core-command service.
	// Empty means the EdgeX docker-network default
	// (http://edgex-core-command:59882).
	CoreCommandURL string
	// CoreMetadataURL is the base URL of the EdgeX core-metadata service.
	// Empty means the EdgeX docker-network default
	// (http://edgex-core-metadata:59869).
	CoreMetadataURL string
}

// ServiceConfig wraps custom structured configuration for the application service.
type ServiceConfig struct {
	NereidAgent NereidAgentConfig
}

// UpdateFromRaw updates the service's full configuration from raw data received from
// the Service Provider.
func (c *ServiceConfig) UpdateFromRaw(rawConfig interface{}) bool {
	configuration, ok := rawConfig.(*ServiceConfig)
	if !ok {
		return false
	}
	*c = *configuration
	return true
}
