// Compatibility shims for the older iOS Safari versions this app still targets.
// Kept in one side-effect-only module so the main entry can load them before
// React (and before any lazily loaded view) runs.

// Safari 15.4. react-markdown calls it while rendering, so a course whose
// default view is an AI summary used to throw and unmount the workspace.
if (typeof Object.hasOwn !== "function") {
  Object.hasOwn = (object, property) => Object.prototype.hasOwnProperty.call(object, property);
}

// Safari 14. The workspace listens for breakpoint and colour-scheme changes
// through MediaQueryList.addEventListener().
if (
  typeof MediaQueryList !== "undefined"
  && typeof MediaQueryList.prototype.addEventListener !== "function"
) {
  MediaQueryList.prototype.addEventListener = function addEventListener(type, listener) {
    if (type === "change") this.addListener(listener);
  };
  MediaQueryList.prototype.removeEventListener = function removeEventListener(type, listener) {
    if (type === "change") this.removeListener(listener);
  };
}
