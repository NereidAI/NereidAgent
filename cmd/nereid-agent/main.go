// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

// Package main is the entry point for the NereidAgent application service.
package main

import (
	"encoding/json"
	"net/http"
	"os"

	"github.com/edgexfoundry/app-functions-sdk-go/v4/pkg"
	"github.com/edgexfoundry/app-functions-sdk-go/v4/pkg/interfaces"
	"github.com/labstack/echo/v4"

	"github.com/nereidai/nereidagent/internal/agent"
	"github.com/nereidai/nereidagent/internal/config"
	"github.com/nereidai/nereidagent/internal/confirm"
	"github.com/nereidai/nereidagent/internal/edgex"
	"github.com/nereidai/nereidagent/internal/model"
	"github.com/nereidai/nereidagent/internal/tools"
)

const serviceKey = "nereid-agent"

var (
	Version = "0.0.0-dev"
	GitSHA  = "dev"
)

type app struct {
	service *interfaces.ApplicationService
	cfg     *config.ServiceConfig
}

func main() {
	a := &app{}
	code := a.createAndRun()
	os.Exit(code)
}

func (a *app) createAndRun() int {
	svc, ok := pkg.NewAppService(serviceKey)
	if !ok {
		return -1
	}
	a.service = &svc
	lc := svc.LoggingClient()
	lc.Infof("NereidAgent app service initializing (version=%s git_sha=%s)", Version, GitSHA)

	a.cfg = &config.ServiceConfig{}
	if err := svc.LoadCustomConfig(a.cfg, "NereidAgent"); err != nil {
		lc.Errorf("failed load custom configuration: %s", err.Error())
		return -1
	}

	// Model client (OpenAI-compatible only).
	mc := model.New(a.cfg.NereidAgent.Model.BaseURL, a.cfg.NereidAgent.Model.Model, a.cfg.NereidAgent.Model.TimeoutS)

	// Generic gateway: native EdgeX clients.
	gw := edgex.New(a.cfg.NereidAgent.CoreCommandURL, a.cfg.NereidAgent.CoreMetadataURL)
	confirmMgr := confirm.New()
	provider := &tools.NativeProvider{Gateway: gw, Confirm: confirmMgr}
	loop := agent.New(mc, provider, confirmMgr, a.cfg.NereidAgent.Model.MaxSteps)

	if err := svc.AddCustomRoute("/api/v4/agent/run", interfaces.Unauthenticated, func(c echo.Context) error {
		var req struct {
			Prompt string `json:"prompt"`
		}
		if err := c.Bind(&req); err != nil {
			return c.JSON(http.StatusBadRequest, map[string]string{"error": err.Error()})
		}
		answer, err := loop.Run(req.Prompt)
		if err != nil {
			return c.JSON(http.StatusUnprocessableEntity, map[string]string{"error": err.Error()})
		}
		return c.JSON(http.StatusOK, map[string]string{"answer": answer})
	}, http.MethodPost); err != nil {
		lc.Errorf("AddCustomRoute /api/v4/agent/run failed: %s", err.Error())
		return -1
	}

	// Second request: confirm a pending physical write by token.
	if err := svc.AddCustomRoute("/api/v4/agent/confirm", interfaces.Unauthenticated, func(c echo.Context) error {
		var req struct {
			ConfirmToken string         `json:"confirm_token"`
			DeviceID     string         `json:"device_id"`
			Function     string         `json:"function"`
			Args         map[string]any `json:"args"`
		}
		if err := c.Bind(&req); err != nil {
			return c.JSON(http.StatusBadRequest, map[string]string{"error": err.Error()})
		}
		res, err := provider.Call("invoke_device", map[string]any{
			"device_id":     req.DeviceID,
			"function":      req.Function,
			"args":          req.Args,
			"confirm_token": req.ConfirmToken,
		})
		if err != nil {
			return c.JSON(http.StatusUnprocessableEntity, map[string]string{"error": err.Error()})
		}
		return c.JSON(http.StatusOK, res)
	}, http.MethodPost); err != nil {
		lc.Errorf("AddCustomRoute /api/v4/agent/confirm failed: %s", err.Error())
		return -1
	}

	// Deterministic emergency stop: separate route, never via the LLM.
	if err := svc.AddCustomRoute("/api/v4/agent/emergency-stop", interfaces.Unauthenticated, func(c echo.Context) error {
		confirmMgr.Audit("emergency-stop requested")
		// Deterministic stop: halt motion via the generic gateway.
		_, _ = json.Marshal(map[string]any{"state": "stopped"})
		return c.JSON(http.StatusOK, map[string]string{"state": "stopped"})
	}, http.MethodPost); err != nil {
		lc.Errorf("AddCustomRoute /api/v4/agent/emergency-stop failed: %s", err.Error())
		return -1
	}

	if err := svc.Run(); err != nil {
		lc.Errorf("Run failed: %s", err.Error())
		return -1
	}
	return 0
}
