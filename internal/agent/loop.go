// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

// Package agent implements the model loop: chat + tool_calls, max_steps.
package agent

import (
	"encoding/json"
	"fmt"

	"github.com/nereidai/nereidagent/internal/confirm"
	"github.com/nereidai/nereidagent/internal/model"
	"github.com/nereidai/nereidagent/internal/tools"
)

// Loop runs a natural-language request through the model/tool loop.
type Loop struct {
	client   *model.Client
	provider tools.ToolProvider
	confirm  *confirm.Manager
	maxSteps int
}

// New creates a Loop.
func New(client *model.Client, provider tools.ToolProvider, confirmMgr *confirm.Manager, maxSteps int) *Loop {
	if maxSteps <= 0 {
		maxSteps = 10
	}
	return &Loop{client: client, provider: provider, confirm: confirmMgr, maxSteps: maxSteps}
}

// Run executes a user prompt and returns the final answer.
func (l *Loop) Run(prompt string) (string, error) {
	messages := []model.Message{{Role: "user", Content: prompt}}
	toolDefs := make([]model.ToolDef, 0, len(tools.MetaTools()))
	for _, t := range tools.MetaTools() {
		d := model.ToolDef{Type: "function", Name: t.Name}
		d.Function.Name = t.Name
		d.Function.Description = t.Description
		d.Function.Parameters = t.Parameters
		toolDefs = append(toolDefs, d)
	}
	for step := 0; step < l.maxSteps; step++ {
		resp, err := l.client.Chat(messages, toolDefs)
		if err != nil {
			return "", fmt.Errorf("step %d: %w", step, err)
		}
		if len(resp.Choices) == 0 {
			return "", fmt.Errorf("step %d: empty choices", step)
		}
		choice := resp.Choices[0].Message
		messages = append(messages, choice)
		if len(choice.ToolCalls) == 0 {
			return choice.Content, nil
		}
		for _, tc := range choice.ToolCalls {
			var args map[string]any
			if err := json.Unmarshal([]byte(tc.Function.Arguments), &args); err != nil {
				args = map[string]any{}
			}
			result, err := l.provider.Call(tc.Function.Name, args)
			if err != nil {
				l.confirm.Audit(fmt.Sprintf("tool %s failed: %v", tc.Function.Name, err))
				return "", fmt.Errorf("tool %s: %w", tc.Function.Name, err)
			}
			if m, ok := result.(map[string]any); ok {
				if _, pending := m["confirmation_required"]; pending {
					// Physical write: stop and surface the token; the
					// second request must confirm it explicitly.
					return fmt.Sprintf("confirmation required: %v", m), nil
				}
			}
			l.confirm.Audit(fmt.Sprintf("tool %s ok", tc.Function.Name))
			messages = append(messages, model.Message{
				Role:       "tool",
				Content:    fmt.Sprintf("%v", result),
				ToolCallID: tc.ID,
			})
		}
	}
	return "", fmt.Errorf("max_steps %d exceeded", l.maxSteps)
}
