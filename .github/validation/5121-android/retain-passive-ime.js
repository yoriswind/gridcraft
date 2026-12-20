// A browser-only treatment. The exact product WASM and native keyboard stay unchanged.
(() => {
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
})();
