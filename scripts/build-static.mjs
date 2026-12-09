
import {
    cpSync,
    mkdirSync,
    readFileSync,
    rmSync,
    writeFileSync
} from 'node:fs';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';

const root = fileURLToPath(new URL('../', import.meta.url));
const app = join(root, 'app');
const dist = join(root, 'dist');

rmSync(dist, { recursive: true, force: true });
mkdirSync(dist, { recursive: true });

// Use the local TypeScript package or an available global compiler.
const compiler = process.platform === 'win32' ? 'tsc.cmd' : 'tsc';

execFileSync(
    compiler,
    ['--outDir', join(dist, 'src')],
    {
        cwd: root,
        stdio: 'inherit',
        shell: process.platform === 'win32'
    }
);

cpSync(join(app, 'public'), dist, { recursive: true });

cpSync(
    join(app, 'style.css'),
    join(dist, 'style.css')
);

writeFileSync(
    join(dist, 'index.html'),
    readFileSync(join(app, 'index.html'), 'utf8')
        .replace('./src/main.ts', './src/main.js')
);

console.log('Static build ready in dist/');
