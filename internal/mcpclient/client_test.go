// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

package mcpclient

import (
	"os"
	"testing"
)

// fakeBridge is a minimal JSON-RPC stdio bridge for tests.
const fakeBridge = `import json,sys
for line in sys.stdin:
    req=json.loads(line)
    if req.get("method")=="initialize":
        sys.stdout.write(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":{"protocolVersion":"2025-03-26"}})+"\n"); sys.stdout.flush()
    elif req.get("method")=="tools/call":
        sys.stdout.write(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":{"ok":True,"name":req["params"]["name"]}})+"\n"); sys.stdout.flush()
    else:
        sys.stdout.write(json.dumps({"jsonrpc":"2.0","id":req["id"],"result":{}})+"\n"); sys.stdout.flush()
`

func TestClientInitializeAndCall(t *testing.T) {
	f, err := os.CreateTemp("", "fake-bridge-*.py")
	if err != nil {
		t.Fatal(err)
	}
	defer os.Remove(f.Name())
	if _, err := f.WriteString(fakeBridge); err != nil {
		t.Fatal(err)
	}
	f.Close()
	c, err := New("python3", f.Name())
	if err != nil {
		t.Fatalf("New: %v", err)
	}
	defer c.Close()
	if err := c.Initialize(); err != nil {
		t.Fatalf("Initialize: %v", err)
	}
	res, err := c.Call("list_devices", map[string]any{})
	if err != nil {
		t.Fatalf("Call: %v", err)
	}
	m, ok := res.(map[string]any)
	if !ok || m["name"] != "list_devices" {
		t.Fatalf("unexpected result: %v", res)
	}
}
