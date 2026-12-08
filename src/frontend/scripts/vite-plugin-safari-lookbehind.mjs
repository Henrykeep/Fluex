// Safari (and every iOS browser, which is WebKit) only learned RegExp lookbehind
// assertions in 16.4. One transitive dependency of react-markdown ships a
// lookbehind inside a regex literal, so on older iPhones the whole markdown
// chunk fails to parse before React can render anything — opening a course
// unmounts the workspace into a blank white page.
//
// That assertion is only a fast path: findEmail() re-checks the character
// before the address (mdast-util-gfm-autolink-literal's previous()), so
// dropping the lookbehind keeps the parser output identical while letting old
// WebKit parse the module at all.
const AUTOLINK_LITERAL_ID = "mdast-util-gfm-autolink-literal/lib/index.js";

const LOOKBEHIND_EMAIL = String.raw`(?<=^|\s|\p{P}|\p{S})`;

export function patchAutolinkLiteralSource(source) {
  if (!source.includes("(?<=")) {
    return source;
  }
  if (!source.includes(LOOKBEHIND_EMAIL)) {
    throw new Error(
      "Safari lookbehind compatibility: the email autolink regex changed in " +
      "mdast-util-gfm-autolink-literal; update scripts/vite-plugin-safari-lookbehind.mjs.",
    );
  }

  const patched = source.replace(LOOKBEHIND_EMAIL, "");
  if (patched.includes("(?<=")) {
    throw new Error("Safari lookbehind compatibility: a lookbehind survived the patch.");
  }
  return patched;
}

export function safariLookbehindCompat() {
  return {
    name: "vsummary:safari-lookbehind-compat",
    enforce: "pre",
    transform(source, id) {
      // Dev serves modules with a `?v=` cache-busting query appended.
      const [pathname] = id.split("?");
      if (!pathname.replace(/\\/g, "/").endsWith(AUTOLINK_LITERAL_ID)) {
        return null;
      }
      return patchAutolinkLiteralSource(source);
    },
  };
}
