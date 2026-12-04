import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { loadTheme, loadPayload } from './vendor/dream-skin/scripts/injector.mjs';

const root = path.dirname(fileURLToPath(import.meta.url));
const [dir, output] = process.argv.slice(2);
if (!dir || !output) throw new Error('Supply the locally selected theme dir and bundle output.');
const theme = await loadTheme(dir, { preferencesPath: path.join(dir, '.preferences.json') });
if (theme.safeCssStatus !== 'validated') throw new Error('Theme did not pass Safe CSS validation.');
const css = await Promise.all(['typography.css','window-chrome.css','sidebar-activity.css']
  .map(name => fs.readFile(path.join(root, 'styles', name), 'utf8')));
theme.safeCssRuntime = [...css, theme.safeCssRuntime].join('\n');
const built = await loadPayload(dir, theme);
const old = '"key":"header-tint","selector":'+JSON.stringify('header:is(.app-header-tint, [data-app-shell-header-edge-scroll], [class*="_Header_"])');
const current = '"key":"header-tint","selector":'+JSON.stringify('header:is(.app-header-tint, [data-app-shell-header-edge-scroll], [class*="_Header_"], [data-app-shell-titlebar="true"])');
if (!built.payload.includes(old)) throw new Error('Pinned titlebar selector is missing.');
const activity = await fs.readFile(path.join(root, 'powertool/sidebar-activity.js'), 'utf8');
const payload = built.payload.replace(old,current)+'\n'+activity;
new Function(payload);
await fs.writeFile(output,payload,'utf8');
