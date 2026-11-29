"""desktop/plugin.js (the Hermes Desktop page, generated from ui/src by ui/build.mjs): syntax, freshness against its
source, Desktop's own lint, the 512 KiB cap, and the page and pane rendered under node with a stub SDK.
See tests/desktop_plugin_harness.mjs."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
NODE = shutil.which("node")
HAVE_MODULES = os.path.isdir(os.path.join(ROOT, "ui", "node_modules"))
# A missing ui/node_modules may only skip on a developer machine or the published tree; CI must never skip silently.
NEEDS_MODULES = unittest.skipUnless(
    HAVE_MODULES or os.environ.get("CI"), "ui/node_modules is missing (run `npm ci --prefix ui`); CI never skips")


@unittest.skipUnless(NODE, "node is not installed")
class DesktopPluginTests(unittest.TestCase):
    def test_plugin_js_syntax(self):
        subprocess.run([NODE, "--check", os.path.join(ROOT, "desktop", "plugin.js")], check=True, timeout=30)

    @NEEDS_MODULES
    def test_generated_files_are_current(self):
        build = os.path.join(ROOT, "ui", "build.mjs")
        if not os.path.isfile(build):
            self.skipTest("ui/ is not part of this tree")
        r = subprocess.run([NODE, build, "--check"], capture_output=True, text=True, timeout=120,
                           encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    @NEEDS_MODULES
    def test_plugin_js_under_the_stub_sdk(self):
        with tempfile.TemporaryDirectory(prefix="crew-desktop-plugin-") as tmp:
            r = subprocess.run([NODE, os.path.join(HERE, "desktop_plugin_harness.mjs"),
                                os.path.join(ROOT, "desktop", "plugin.js"), tmp],
                               capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"OK \d+ checks")

    @NEEDS_MODULES
    def test_ui_unit_tests(self):
        """ui/src/**/__tests__/*.test.tsx (StatusChip.test.tsx: which tickets the session-row chip counts), run by ui/test.mjs."""
        r = subprocess.run([NODE, os.path.join(ROOT, "ui", "test.mjs")], capture_output=True, text=True, timeout=120,
                           encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"StatusChip\.test\.tsx: OK \d+ checks")

    @NEEDS_MODULES
    def test_app_js_in_the_browser_shell_and_the_dashboard_tab(self):
        """scripts/crew_dashboard/app.js (the standalone shell's script and the tab's) under jsdom: route from the
        address bar, history, a hosted mount with a base and a fetch, an exported snapshot, and the dashboard tab
        (dashboard/dist/index.js) mounting it through a stub SDK. tests/browser_app_harness.mjs"""
        r = subprocess.run([NODE, os.path.join(HERE, "browser_app_harness.mjs"),
                            os.path.join(ROOT, "scripts", "crew_dashboard", "app.js"),
                            os.path.join(ROOT, "dashboard", "dist", "index.js")],
                           capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"OK \d+ checks")

    def test_plugin_js_under_the_desktop_size_cap(self):
        self.assertLess(os.path.getsize(os.path.join(ROOT, "desktop", "plugin.js")), 512 * 1024)

    def test_flow_pane_arrives_collapsed(self):
        """The flow pane is OFF by default: Desktop's pane shell minimizes a pane whose data says defaultCollapsed on
        first adoption (apps/desktop/src/components/pane-shell/tree/store.ts), so it stops taking 260px of the chat."""
        import re
        for rel in (("ui", "src", "desktop.tsx"), ("desktop", "plugin.js")):
            with open(os.path.join(ROOT, *rel), encoding="utf-8") as fh:
                src = fh.read()
            m = re.search(r"id: ['\"]flow['\"],[\s\S]{0,200}?data: \{([^}]*)\}", src)
            self.assertIsNotNone(m, "/".join(rel) + ": no flow pane registration")
            assert m is not None
            self.assertRegex(m.group(1), r"defaultCollapsed: true", "/".join(rel))

    def test_desktop_surface_lint_is_clean(self):
        hermes = os.path.expanduser("~/.hermes/hermes-agent")
        if not os.path.isdir(hermes):
            hermes = os.environ.get("HERMES_AGENT_DIR", "")
        if hermes:
            sys.path.insert(0, hermes)
        try:
            from hermes_cli.plugin_validate_desktop import desktop_surface_hits
        except ImportError:
            self.skipTest("hermes_cli.plugin_validate_desktop is not importable")
        finally:
            if hermes and sys.path and sys.path[0] == hermes:
                sys.path.pop(0)
        self.assertEqual(desktop_surface_hits(Path(ROOT)), [])

    def test_install_ships_the_desktop_half(self):
        with open(os.path.join(ROOT, "install.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertRegex(src, r'(?s)PLUGIN_FILES = \(\[.*?"desktop/plugin\.js"')
        # this suite also runs on the published tree, so the file being here is the proof that it ships
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "desktop", "plugin.js")))

    def test_watch_blocked_skips_overlapping_and_hidden_ticks(self):
        """watchBlocked never stacks concurrent /board.json polls while one is in flight or while document.hidden."""
        probe = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const [pluginPath, tmp] = process.argv.slice(2);
globalThis.document = { hidden: false, visibilityState: 'visible', addEventListener() {}, removeEventListener() {} };

fs.writeFileSync(path.join(tmp, 'sdk.mjs'), `
export const ROUTES_AREA = 'routes', SIDEBAR_NAV_AREA = 'sidebar.nav', PANES_AREA = 'panes';
export const STATUSBAR_AREAS = { right: 'statusBar.right' };
export const SESSION_ROW_AREAS = { leading: 'sessionRow.leading', trailing: 'sessionRow.trailing' };
export const useTheme = () => ({ theme: {}, renderedMode: 'light' });
export const host = {
  notify: n => { (globalThis.__toasts = globalThis.__toasts || []).push(n); return n.id; },
  navigate: () => {}
};
`);
const pluginSrc = fs.readFileSync(pluginPath, 'utf8');
const knownReact = new Set(['Fragment', 'createContext', 'useContext', 'useEffect', 'useLayoutEffect', 'useMemo', 'useRef', 'useState', 'useCallback', 'useId', 'useSyncExternalStore']);
for (const m of pluginSrc.matchAll(/import\s*\{([^}]+)\}\s*from\s*['"]react['"]/g)) {
  for (const part of m[1].split(',')) {
    const name = part.trim().split(/\s+as\s+/)[0].trim();
    if (name) knownReact.add(name);
  }
}
const extraExports = [...knownReact]
  .filter(n => !['Fragment', 'createContext', 'useContext', 'useEffect', 'useLayoutEffect', 'useMemo', 'useRef', 'useState', 'useCallback'].includes(n))
  .map(n => `export const ${n} = () => undefined;`).join('\n');
fs.writeFileSync(path.join(tmp, 'react.mjs'), `
export default {};
export const Fragment = Symbol('Fragment');
export const createContext = v => ({ Provider: () => null, _currentValue: v });
export const useContext = c => c._currentValue;
export const useEffect = () => {};
export const useLayoutEffect = () => {};
export const useMemo = fn => fn();
export const useRef = v => ({ current: v });
export const useState = v => [typeof v === 'function' ? v() : v, () => {}];
export const useCallback = fn => fn;
${extraExports}
`);
fs.writeFileSync(path.join(tmp, 'jsx.mjs'), `
export const Fragment = Symbol('Fragment');
export const jsx = () => null;
export const jsxs = () => null;
`);

const raw = pluginSrc
  .replace(/(from )['"]@hermes\/plugin-sdk['"]/g, '$1"./sdk.mjs"')
  .replace(/(from )['"]react\/jsx-runtime['"]/g, '$1"./jsx.mjs"')
  .replace(/(from )['"]react['"]/g, '$1"./react.mjs"');
const modPath = path.join(tmp, 'plugin-watch-probe.mjs');
fs.writeFileSync(modPath, raw);
const plugin = (await import(pathToFileURL(modPath).href)).default;

const pending = [];
let calls = 0;
const timers = [];
let disposed = 0;
plugin.register({
  registerMany: () => {},
  setInterval: (fn, ms) => { timers.push({ fn, ms }); return () => { disposed++; }; },
  onDispose: fn => { globalThis.__dispose = fn; },
  rest: p => {
    assert.equal(p, '/board.json');
    calls++;
    return new Promise(resolve => pending.push(resolve));
  }
});

assert.equal(calls, 1, 'initial watchBlocked poll starts once');
assert.equal(timers.length, 1, 'one 5s interval registered');

// Fire 3 interval ticks while initial request is still in flight -> zero overlapping requests
timers[0].fn();
timers[0].fn();
timers[0].fn();
assert.equal(calls, 1, 'in-flight poll suppresses overlapping interval ticks');

// Resolve initial baseline request and let microtasks flush
pending.shift()({ lanes: [{ key: 'blocked', tiles: [] }] });
await new Promise(r => setTimeout(r, 10));

// Hidden document (visibilityState === 'hidden') suppresses background ticks
globalThis.document.hidden = true;
globalThis.document.visibilityState = 'hidden';
timers[0].fn();
await new Promise(r => setTimeout(r, 10));
assert.equal(calls, 1, 'visibilityState===hidden skips background poll');

// Hidden document override (hidden === true while visibilityState === 'visible') also suppresses ticks
globalThis.document.hidden = true;
globalThis.document.visibilityState = 'visible';
timers[0].fn();
await new Promise(r => setTimeout(r, 10));
assert.equal(calls, 1, 'document.hidden===true skips background poll');

// JSDOM default prerender state (visibilityState === 'prerender', hidden === true) is NOT treated as hidden
globalThis.document.hidden = true;
globalThis.document.visibilityState = 'prerender';
timers[0].fn();
await new Promise(r => setTimeout(r, 10));
assert.equal(calls, 2, 'prerender document allows poll in JSDOM');
pending.shift()({ lanes: [{ key: 'blocked', tiles: [] }] });
await new Promise(r => setTimeout(r, 10));

// Visible document resumes polling and surfaces newly blocked card
globalThis.document.hidden = false;
globalThis.document.visibilityState = 'visible';
timers[0].fn();
await new Promise(r => setTimeout(r, 10));
assert.equal(calls, 3, 'visible document resumes polling after prior settled');
pending.shift()({ lanes: [{ key: 'blocked', tiles: [{ id: 't_blk1', title: 'Stuck', status: 'blocked' }] }] });
await new Promise(r => setTimeout(r, 10));
assert.equal((globalThis.__toasts || []).length, 1, 'newly blocked card triggers toast after resume');
console.log('OK watchBlocked overlap+hidden probe');
"""
        with tempfile.TemporaryDirectory(prefix="crew-watch-blocked-") as tmp:
            probe_file = os.path.join(tmp, "probe.mjs")
            Path(probe_file).write_text(probe, encoding="utf-8")
            r = subprocess.run([NODE, probe_file, os.path.join(ROOT, "desktop", "plugin.js"), tmp],
                               capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK watchBlocked overlap+hidden probe", r.stdout)

if __name__ == "__main__":
    unittest.main()
