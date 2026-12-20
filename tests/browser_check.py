"""Headless Chrome functional checks against the running local MVP."""

import base64
import json
import os
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from websockets.sync.client import connect

ROOT = Path(__file__).resolve().parents[1]
SCREENSHOTS = ROOT / "docs" / "screenshots"
CHROME = os.environ.get("CHROME_PATH", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
APP = "http://localhost:5173"
API = "http://127.0.0.1:8000"


class Browser:
    def __init__(self, ws):
        self.ws = ws
        self.ident = 0
        self.errors = []
        self.failed = []
        self.requests = {}
        self.checks = []

    def event(self, message):
        method, p = message.get("method"), message.get("params", {})
        if method == "Runtime.consoleAPICalled" and p.get("type") == "error":
            self.errors.append(str(p.get("args")))
        if method == "Runtime.exceptionThrown":
            self.errors.append(str(p.get("exceptionDetails", {}).get("text")))
        if method == "Log.entryAdded" and p.get("entry", {}).get("level") == "error":
            self.errors.append(p["entry"].get("text"))
        if method == "Network.requestWillBeSent":
            self.requests[p["requestId"]] = p["request"]["url"]
        if method == "Network.loadingFailed":
            self.failed.append({"url": self.requests.get(p["requestId"]),
                                "error": p.get("errorText"), "canceled": p.get("canceled", False)})
        if method == "Network.responseReceived" and p["response"]["status"] >= 400:
            self.failed.append({"url": p["response"]["url"], "status": p["response"]["status"]})

    def call(self, method, params=None):
        self.ident += 1
        ident = self.ident
        self.ws.send(json.dumps({"id": ident, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self.ws.recv(timeout=90))
            if message.get("id") == ident:
                if "error" in message:
                    raise RuntimeError(message["error"])
                return message.get("result", {})
            self.event(message)

    def evaluate(self, expression):
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True,
                                                "awaitPromise": True})
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"].get("text"))
        return result.get("result", {}).get("value")

    def wait(self, expression, timeout=45):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.evaluate(expression):
                return
            time.sleep(0.25)
        raise TimeoutError(expression)

    def click(self, selector, text):
        self.evaluate(f"""Array.from(document.querySelectorAll({json.dumps(selector)}))
            .find(e => e.textContent.trim() === {json.dumps(text)}).click()""")

    def select(self, selector, value):
        self.evaluate(f"""(() => {{
          const el = document.querySelector({json.dumps(selector)});
          Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(el, {json.dumps(value)});
          el.dispatchEvent(new Event('change', {{bubbles:true}}));
        }})()""")

    def shot(self, name):
        result = self.call("Page.captureScreenshot", {"format": "png"})
        (SCREENSHOTS / f"{name}.png").write_bytes(base64.b64decode(result["data"]))

    def counts(self, state, kind="0"):
        query = f"/api/regions/{state}/summary?start=2025-10-15&end=2025-11-15&type={kind}"
        with urllib.request.urlopen(API + query, timeout=90) as r:
            data = json.load(r)
        expected = [data[s] for s in ("modis", "viirs", "merged")]
        js = """Array.from(document.querySelectorAll('.count-card strong'))
            .map(e => Number(e.textContent.replace(/[^0-9]/g, '')))"""
        self.wait(f"JSON.stringify({js}) === JSON.stringify({json.dumps(expected)})")
        self.checks.append({"state": state, "type": kind, "screen_counts": self.evaluate(js)})

    def anomaly_counts(self, state, year, kind="0"):
        with urllib.request.urlopen(
            API + f"/api/regions/{state}/anomaly?year={year}&month=11&type={kind}", timeout=90
        ) as r:
            data = json.load(r)["analysis"]
        expected = [data[s]["current"] for s in ("modis", "viirs", "merged")]
        js = """Array.from(document.querySelectorAll('.analysis-value'))
            .map(e => Number(e.textContent.replace(/[^0-9]/g, '')))"""
        self.wait(f"JSON.stringify({js}) === JSON.stringify({json.dumps(expected)})")
        self.checks.append({"anomaly": state, "year": year, "type": kind,
                            "screen_counts": self.evaluate(js)})

    def calendar_count(self, state, sensor):
        with urllib.request.urlopen(API + f"/api/regions/{state}/calendar", timeout=90) as r:
            months = json.load(r)["months"]
        expected = next(m[sensor] for m in months if m["year"] == 2025 and m["month"] == 11)
        js = """Number(document.querySelector('.heat[aria-label^="Nov 2025:"]')
            ?.textContent.replace(/[^0-9]/g, ''))"""
        self.wait(f"{js} === {expected}")
        self.checks.append({"calendar": state, "sensor": sensor, "november_2025": expected})


def main():
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="nigaah-chrome-") as profile:
        process = subprocess.Popen([
            CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
            "--no-default-browser-check", "--disable-background-networking",
            "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
            f"--user-data-dir={profile}", "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file = Path(profile) / "DevToolsActivePort"
            for _ in range(200):
                if port_file.exists():
                    break
                if process.poll() is not None:
                    raise RuntimeError("Chrome exited before starting")
                time.sleep(0.1)
            port = port_file.read_text().splitlines()[0]
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list") as r:
                page = next(x for x in json.load(r) if x["type"] == "page")
            with connect(page["webSocketDebuggerUrl"], max_size=30_000_000) as ws:
                browser = Browser(ws)
                for domain in ("Page", "Runtime", "Network", "Log"):
                    browser.call(domain + ".enable")
                browser.call("Emulation.setDeviceMetricsOverride", {
                    "width": 1440, "height": 1000, "deviceScaleFactor": 1, "mobile": False})
                browser.call("Page.navigate", {"url": APP})
                browser.wait("!!document.querySelector('.map-svg') && !!document.querySelector('.count-card strong')")
                browser.counts("Punjab")
                browser.shot("map")
                browser.select("#state", "Uttarakhand")
                browser.click(".segments button", "MODIS")
                browser.select("#kind", "all")
                browser.counts("Uttarakhand", "all")
                browser.wait("document.querySelector('.panel-heading h2').textContent.includes('MODIS')")
                browser.click("nav button", "Burning Calendar")
                browser.wait("!!document.querySelector('.calendar')")
                browser.select("#state", "Odisha")
                browser.click(".segments button", "VIIRS")
                browser.select("#kind", "0")
                browser.counts("Odisha")
                browser.wait("document.querySelector('.panel-heading h2').textContent.includes('Suomi VIIRS') && !!document.querySelector('.heat:not(.missing)')")
                browser.calendar_count("Odisha", "viirs")
                browser.select("#state", "Punjab")
                browser.click(".segments button", "Merged")
                browser.counts("Punjab")
                browser.calendar_count("Punjab", "merged")
                browser.shot("calendar")
                browser.click("nav button", "Anomaly")
                browser.wait("document.querySelectorAll('.analysis-card').length === 3")
                browser.anomaly_counts("Punjab", 2025)
                browser.shot("anomaly-punjab-2025-11")
                browser.select("#year", "2024")
                browser.anomaly_counts("Punjab", 2024)
                browser.shot("anomaly-punjab-2024-11")
                browser.select("#state", "Uttarakhand")
                browser.select("#kind", "all")
                browser.anomaly_counts("Uttarakhand", 2024, "all")
                browser.click("nav button", "Method")
                browser.wait("!!document.querySelector('.method-grid blockquote')")
                browser.shot("method")
                (ROOT / "docs" / "method-text.txt").write_text(
                    browser.evaluate("document.querySelector('.method-grid').innerText"),
                    encoding="utf-8",
                )
                browser.checks.append({"method_cards": browser.evaluate("document.querySelectorAll('.method-card').length")})
                browser.call("Browser.close")
                report = {"checks": browser.checks, "console_errors": browser.errors,
                          "failed_requests": [r for r in browser.failed if not r.get("canceled")],
                          "canceled_requests": [r for r in browser.failed if r.get("canceled")]}
                (ROOT / "docs" / "browser-verification.json").write_text(
                    json.dumps(report, indent=2), encoding="utf-8")
                print(json.dumps(report, indent=2))
        finally:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
