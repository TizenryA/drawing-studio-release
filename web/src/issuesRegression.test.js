import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { formatRetainedSyncProgress } from './taskData.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');

test('Issue #2: picker cards and items prevent flex vertical compression', () => {
  const css = fs.readFileSync(path.join(ROOT, 'web/src/styles.css'), 'utf8');
  const cardBlock = css.match(/\.picker-card\s*\{[\s\S]*?\}/);
  assert.ok(cardBlock, '.picker-card rule must exist');
  assert.match(cardBlock[0], /flex-shrink:\s*0\s*;/);

  const itemBlock = css.match(/\.picker-item\s*\{[\s\S]*?\}/);
  assert.ok(itemBlock, '.picker-item rule must exist');
  assert.match(itemBlock[0], /flex-shrink:\s*0\s*;/);
});

test('Issue #3: formatRetainedSyncProgress formats resumable bytes on failed/cancelled items only', () => {
  const gb = 1073741824;
  const failed = formatRetainedSyncProgress({
    status: 'failed',
    stage: 'failed',
    filename: 'moss_image_sft_int8_convrot.safetensors',
    downloaded_bytes: 5.77 * gb,
    total_bytes: 6.94 * gb,
    download_progress: 5.77 / 6.94,
  });
  assert.ok(failed);
  assert.equal(failed.bytesText, '5.77 / 6.94 GB');
  assert.equal(Math.round(failed.percent), 83);
  assert.match(failed.summary, /断点已保留/);
  assert.match(failed.summary, /自动续传/);

  assert.equal(formatRetainedSyncProgress({ status: 'completed', downloaded_bytes: 5 * gb, total_bytes: 5 * gb }), null);
  assert.equal(formatRetainedSyncProgress({ status: 'failed', downloaded_bytes: 0, total_bytes: 5 * gb }), null);
});

test('Issue #5: OAuth setup docs, OAuthPanel links, and Windows launch scripts exist', () => {
  const oauthDoc = fs.readFileSync(path.join(ROOT, 'docs/OAUTH_SETUP.md'), 'utf8');
  assert.match(oauthDoc, /https:\/\/console\.cloud\.google\.com\/projectcreate/);
  assert.match(oauthDoc, /https:\/\/console\.cloud\.google\.com\/apis\/library\/drive\.googleapis\.com/);
  assert.match(oauthDoc, /https:\/\/console\.cloud\.google\.com\/auth\/audience/);
  assert.match(oauthDoc, /https:\/\/console\.cloud\.google\.com\/auth\/clients\/create/);
  assert.match(oauthDoc, /403.*access_denied/);

  const panelJsx = fs.readFileSync(path.join(ROOT, 'web/src/components/OAuthPanel.jsx'), 'utf8');
  assert.match(panelJsx, /https:\/\/console\.cloud\.google\.com\/auth\/audience/);
  assert.match(panelJsx, /https:\/\/console\.cloud\.google\.com\/auth\/clients\/create/);

  const ps1 = fs.readFileSync(path.join(ROOT, 'ops/start-windows.ps1'), 'utf8');
  assert.match(ps1, /uvicorn backend\.main:app/);
  assert.match(ps1, /admin-password/);
  assert.match(ps1, /HTTP_PROXY/);

  const bat = fs.readFileSync(path.join(ROOT, 'ops/start-windows.bat'), 'utf8');
  assert.match(bat, /start-windows\.ps1/);
});
