// Helpers shared by the front checks. Dependencies come from the sandbox's node_modules
// (current folder), not from the bench's folder.
import { createRequire } from 'node:module';
import { join } from 'node:path';

export const req = createRequire(join(process.cwd(), 'package.json'));

let failures = 0;
export function expect(label, ok) {
    if (!ok) {
        failures++;
        console.log(`FAIL: ${label}`);
    }
}
export function finish() {
    if (failures === 0) console.log('OK');
    process.exit(failures === 0 ? 0 : 1);
}
export async function guard(label, fn) {
    try {
        await fn();
    } catch (err) {
        expect(`${label} (${err.message})`, false);
    }
}
