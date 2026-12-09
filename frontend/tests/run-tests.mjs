import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(__dirname, '..');
const require = createRequire(import.meta.url);
const esbuild = require(path.join(frontendDir, 'node_modules', 'esbuild'));

const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'vlla-frontend-test-'));
const entries = [
  'v1_1_ui_and_client.test.tsx',
  'v1_2_ui.test.tsx',
  'v1_3_timeline_ui.test.tsx',
  'v1_3_documents_ui.test.tsx',
];

try {
  const outfiles = [];
  for (const entry of entries) {
    const outfile = path.join(tempDir, entry.replace(/\.tsx$/, '.cjs'));
    await esbuild.build({
      entryPoints: [path.join(__dirname, entry)],
      outfile,
      bundle: true,
      platform: 'node',
      format: 'cjs',
      jsx: 'automatic',
      target: ['node20'],
      logLevel: 'silent',
    });
    outfiles.push(outfile);
  }
  execFileSync(process.execPath, ['--test', ...outfiles], { stdio: 'inherit' });
} finally {
  fs.rmSync(tempDir, { recursive: true, force: true });
}
