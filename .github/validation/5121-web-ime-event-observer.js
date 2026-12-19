// Install before navigation on the loopback page serving the exact #5121 bundle.
// This observer never focuses a control or synthesizes input.
(() => {
    if (location.hostname !== "127.0.0.1" || window.gridcraftImeEvidence) return;

    const events = [];
    const knownData = new Set(["", "ㅎ", "하", "한", "ㅏ", "ㄴ", "g", "k", "s"]);
    const element = (node) => node && {
        tag: node.tagName ?? null,
        id: node.id || null,
        inputMode: node.getAttribute?.("inputmode") ?? null,
    };
    const focus = () => element(document.activeElement);
    const save = (event) => {
        if (events.length < 240) events.push({ ms: performance.now(), ...event });
    };
    const snapshot = (label) => save({ label, active: focus() });

    for (const type of [
        "focusin", "focusout", "pointerdown", "keydown",
        "compositionstart", "compositionupdate", "compositionend",
        "beforeinput", "input",
    ]) {
        document.addEventListener(type, (event) => {
            const data = typeof event.data === "string" ? event.data : null;
            save({
                type,
                trusted: event.isTrusted,
                target: element(event.target),
                active: focus(),
                pointer: event.pointerType ?? null,
                key: event.key && event.key.length > 1 ? event.key : null,
                composing: event.isComposing ?? null,
                inputType: event.inputType ?? null,
                data: data === null || knownData.has(data) ? data : "[other test data]",
            });
        }, { capture: true, passive: true });
    }

    window.gridcraftImeEvidence = Object.freeze({
        snapshot,
        read: () => ({
            coarse: matchMedia("(pointer: coarse)").matches,
            noHover: matchMedia("(hover: none)").matches,
            maxTouchPoints: navigator.maxTouchPoints,
            active: focus(),
            events: events.slice(),
        }),
    });
    snapshot("before app startup");
    document.addEventListener("DOMContentLoaded", () => snapshot("document ready"), { once: true });
})();
