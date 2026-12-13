// Visible gate: compiles a Vue component and prints any errors.
// With --out, also writes the compiled JS module (used by the hidden check).
import { readFileSync, writeFileSync } from 'node:fs';
import { req } from './_front.mjs';

const sfc = req('@vue/compiler-sfc');
const file = process.argv[2];
const outIndex = process.argv.indexOf('--out');
const { descriptor, errors } = sfc.parse(readFileSync(file, 'utf8'), { filename: file });
const problems = errors.map((e) => e.message);
let code = '';
if (!problems.length) {
    if (!descriptor.scriptSetup) problems.push('the component must use <script setup>');
    if (!descriptor.template) problems.push('<template> block missing');
}
if (!problems.length) {
    try {
        const script = sfc.compileScript(descriptor, { id: 'bench', inlineTemplate: true });
        code = script.content;
    } catch (err) {
        problems.push(err.message);
    }
}
if (problems.length) {
    console.log(problems.join('\n'));
    process.exit(1);
}
if (outIndex > -1) writeFileSync(process.argv[outIndex + 1], code);
