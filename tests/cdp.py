"""Minimal Chrome DevTools Protocol client for driving the CEP panel in tests."""
import base64
import itertools
import json
import time
import urllib.request

import websocket

PORT = 8091


def panel_available(port=PORT):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=1) as r:
            return any(t.get("title") == "Audio Sync" for t in json.load(r))
    except OSError:
        return False


class Panel:
    def __init__(self, port=PORT):
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2) as r:
            target = next(t for t in json.load(r) if t.get("title") == "Audio Sync")
        self.ws = websocket.create_connection(target["webSocketDebuggerUrl"], timeout=600,
                                              suppress_origin=True)
        self.ids = itertools.count(1)

    def call(self, method, **params):
        mid = next(self.ids)
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg["result"]

    def eval(self, expr, await_promise=True):
        """Evaluates JS in the panel and returns the JSON-serialisable value."""
        res = self.call("Runtime.evaluate", expression=expr, awaitPromise=await_promise, returnByValue=True)
        if "exceptionDetails" in res:
            raise RuntimeError(res["exceptionDetails"].get("exception", {}).get("description")
                               or res["exceptionDetails"])
        return res["result"].get("value")

    def host(self, script):
        """Runs ExtendScript through the panel and returns its parsed JSON."""
        return self.eval(f"avs.evalHost({json.dumps(script)})")

    def wait(self, expr, timeout=600, interval=0.25):
        end = time.time() + timeout
        while time.time() < end:
            if self.eval(expr):
                return
            time.sleep(interval)
        raise TimeoutError(expr)

    def click(self, element_id):
        self.eval(f"document.getElementById({json.dumps(element_id)}).click()", await_promise=False)

    def screenshot(self, path):
        data = self.call("Page.captureScreenshot", format="png")["data"]
        with open(path, "wb") as f:
            f.write(base64.b64decode(data))
        return path

    def reload(self):
        self.call("Page.reload", ignoreCache=True)
        time.sleep(1.5)
        self.wait("!!(window.avs && avs.state.seq !== undefined)", timeout=20)

    def close(self):
        self.ws.close()
