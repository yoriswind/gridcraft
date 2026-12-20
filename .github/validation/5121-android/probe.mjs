import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const target = "http://127.0.0.1:8765";
const cdpEndpoint = "http://127.0.0.1:9222";
const output = process.argv[2];
const results = {
    source: "ed99f55012eb7e2b8f4182158a19dbb91e661f09",
    bundleArtifact: 17321159963,
    scope: "Android emulator, Android System WebView and native keyboard insets",
    states: {},
};
const adb = (...args) => execFileSync("adb", args, { timeout: 10000 });
let socket;

function requireCondition(condition, label) {
    if (!condition) throw new Error(label);
}

async function waitFor(label, predicate, seconds = 20) {
    const end = Date.now() + seconds * 1000;
    while (Date.now() < end) {
        const value = await predicate();
        if (value) return value;
        await delay(150);
    }
    throw new Error("Timed out waiting for " + label);
}

let sequence = 0;
function cdp(method, params = {}) {
    return new Promise((resolve, reject) => {
        const id = ++sequence;
        const timer = setTimeout(() => {
            socket.removeEventListener("message", received);
            reject(new Error("CDP timed out for " + method));
        }, 15000);
        function received(event) {
            const reply = JSON.parse(event.data);
            if (reply.id !== id) return;
            clearTimeout(timer);
            socket.removeEventListener("message", received);
            if (reply.error) reject(new Error(JSON.stringify(reply.error)));
            else resolve(reply.result);
        }
        socket.addEventListener("message", received);
        socket.send(JSON.stringify({ id, method, params }));
    });
}

async function evaluate(expression) {
    const reply = await cdp("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (reply.exceptionDetails) throw new Error(JSON.stringify(reply.exceptionDetails));
    return reply.result.value;
}

async function tap(x, y) {
    await cdp("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x, y }] });
    await delay(35);
    await cdp("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
}

const keyboardInset = () => evaluate("AndroidKeyboardProbe.bottomInset()");
async function snapshot(label) {
    const name = JSON.stringify(label);
    const state = await evaluate(`(() => {
        gridcraftImeEvidence.snapshot(${name});
        return { browser: gridcraftImeEvidence.read(), inset: AndroidKeyboardProbe.bottomInset(),
                 viewport: visualViewport.height };
    })()`);
    results.states[label] = state;
    writeFileSync(join(output, label + ".png"), adb("exec-out", "screencap", "-p"));
    return state;
}

async function tapElement(selector) {
    const [x, y] = await evaluate(`(() => {
        const rect = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect();
        return [rect.x + rect.width / 2, rect.y + rect.height / 2];
    })()`);
    await tap(x, y);
}

async function hideKeyboard() {
    if (await keyboardInset() > 0) adb("shell", "input", "keyevent", "KEYCODE_BACK");
    await waitFor("native keyboard to hide", async () => await keyboardInset() === 0);
}

async function calibration() {
    await cdp("Page.navigate", { url: target + "/ime-control.html?android" });
    await waitFor("control page", () => evaluate("Boolean(location.search === '?android' && window.gridcraftImeEvidence && document.getElementById('text'))"));
    await snapshot("plain-startup");
    await tapElement("#text");
    await waitFor("ordinary input's native Android keyboard", async () => await keyboardInset() > 0);
    const shown = await snapshot("plain-text-keyboard");
    requireCondition(shown.browser.active.id === "text", "Calibration input did not receive focus");
    await hideKeyboard();
    await tapElement("#none");
    await delay(600);
    const suppressed = await snapshot("plain-none-keyboard");
    requireCondition(suppressed.browser.active.id === "none" && suppressed.inset === 0,
                     "The focused inputmode none calibration did not suppress the native keyboard");
}

// A browser-only treatment. The build and native IME stay unchanged.
const retainPassiveIme = `(() => {
    const originalMatch = window.matchMedia.bind(window);
    window.matchMedia = (query) => query === "(pointer: coarse) and (hover: none)"
        ? originalMatch("not all") : originalMatch(query);
    const insert = Node.prototype.insertBefore;
    Node.prototype.insertBefore = function (node, next) {
        const canvas = document.getElementById("gridcraft_canvas");
        if (canvas && canvas.parentNode === this && next === canvas.nextSibling
            && node instanceof HTMLInputElement && node.type === "text"
            && node.getAttribute("autocapitalize") === "off") {
            node.setAttribute("inputmode", "none");
        }
        return insert.call(this, node, next);
    };
})();`;

async function grid(label, treatment) {
    await hideKeyboard();
    const script = treatment ? await cdp("Page.addScriptToEvaluateOnNewDocument", { source: retainPassiveIme }) : null;
    try {
        await cdp("Page.navigate", { url: target + "/index.html?webgl&profile=" + label });
        const search = JSON.stringify("?webgl&profile=" + label);
        await waitFor(label + " app to start", () => evaluate(
            `Boolean(location.search === ${search} && window.gridcraftImeEvidence &&
                      typeof window.gridcraft?.execute === 'function' && !document.getElementById('gridcraft_loading'))`
        ), 65);
        await delay(500);
        const startup = await snapshot(label + "-startup");
        requireCondition(startup.browser.coarse && startup.browser.noHover, "The Android WebView lacks native coarse/no-hover media");
        let [x, y] = await waitFor(label + " grid bounds", () => evaluate("window.gridcraft.uiInspect().then(v => v.grid)"));
        x += 93;
        y += 32;
        const selection = () => evaluate("window.gridcraft.docInspect().then(v => v.activeCell)");
        const previous = await selection();
        await tap(x, y);
        await waitFor(label + " passive selection", async () => await selection() !== previous);
        requireCondition(await evaluate("window.gridcraft.uiInspect().then(v => v.editor === null)"),
                         "A passive tap opened the editor");
        await delay(600);
        const passive = await snapshot(label + "-passive");
        if (treatment) {
            requireCondition(passive.browser.active.tag === "INPUT" && passive.browser.active.inputMode === "none",
                             "The diagnostic passive text agent was not focused with inputmode none");
            // Switch the hint before a deliberate edit gesture, as a future implementation must.
            await evaluate("document.querySelector('#gridcraft_canvas + input').setAttribute('inputmode','text')");
        }
        await tap(x, y);
        await delay(65);
        await tap(x, y);
        await waitFor(label + " deliberate editor", () =>
            evaluate("window.gridcraft.uiInspect().then(v => v.editor !== null)"));
        await delay(1000);
        await snapshot(label + "-deliberate");
    } finally {
        if (script) await cdp("Page.removeScriptToEvaluateOnNewDocument", { identifier: script.identifier });
    }
}

try {
    const page = await waitFor("Android WebView CDP target", async () => {
        try {
            const response = await fetch(cdpEndpoint + "/json/list", { signal: AbortSignal.timeout(3000) });
            const tabs = await response.json();
            return tabs.find(tab => tab.type === "page" && tab.url.startsWith(target));
        } catch {
            return null;
        }
    });
    socket = new WebSocket(page.webSocketDebuggerUrl);
    await waitFor("CDP connection", () => socket.readyState === WebSocket.OPEN);
    results.versions = await cdp("Browser.getVersion");
    const observer = readFileSync(new URL("../5121-web-ime-event-observer.js", import.meta.url), "utf8");
    await cdp("Page.addScriptToEvaluateOnNewDocument", { source: observer });
    await calibration();
    await grid("ready", false);
    await grid("hint", true);
    results.status = "completed";
} catch (error) {
    results.status = "inconclusive";
    results.error = error.message;
    process.exitCode = 1;
} finally {
    socket?.close();
    writeFileSync(join(output, "keyboard-runtime.json"), JSON.stringify(results, null, 2) + "\n");
    console.log(JSON.stringify({ status: results.status, error: results.error, states: Object.keys(results.states) }));
}
