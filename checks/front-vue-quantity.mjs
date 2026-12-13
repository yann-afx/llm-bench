import { execFileSync } from 'node:child_process';
import { join } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { expect, finish, guard, req } from './_front.mjs';

await guard('component mount', async () => {
    const out = join(process.cwd(), 'components/.QuantityPicker.compiled.mjs');
    execFileSync(process.execPath, [fileURLToPath(new URL('./vue-compile.mjs', import.meta.url)),
        'components/QuantityPicker.vue', '--out', out]);

    const { JSDOM } = req('jsdom');
    const dom = new JSDOM('<!doctype html><html><body></body></html>');
    for (const key of ['window', 'document', 'navigator', 'Element', 'HTMLElement', 'SVGElement',
        'Node', 'Event', 'MouseEvent', 'KeyboardEvent', 'InputEvent', 'ShadowRoot', 'MathMLElement']) {
        if (dom.window[key]) {
            Object.defineProperty(globalThis, key, { value: key === 'window' ? dom.window : dom.window[key], configurable: true });
        }
    }
    const { mount } = req('@vue/test-utils');
    const Component = (await import(pathToFileURL(out).href)).default;

    const make = (props) => mount(Component, { props });
    const minus = (w) => w.find('button[aria-label="Diminuer"]');
    const plus = (w) => w.find('button[aria-label="Augmenter"]');
    const last = (w) => (w.emitted('update:modelValue') || []).at(-1)?.[0];

    let w = make({ modelValue: 2, min: 1, max: 3 });
    expect('buttons and field present', minus(w).exists() && plus(w).exists() && w.find('input[type="number"]').exists());
    if (!minus(w).exists() || !plus(w).exists() || !w.find('input[type="number"]').exists()) return;
    expect('value displayed', w.find('input').element.value === '2');
    expect('Bootstrap group', w.find('.input-group').exists() && minus(w).classes().includes('btn'));
    expect('no button disabled in the middle', !minus(w).element.disabled && !plus(w).element.disabled);
    await plus(w).trigger('click');
    expect('plus emits 3', last(w) === 3);
    await minus(w).trigger('click');
    expect('minus emits 1', last(w) === 1);

    w = make({ modelValue: 1, min: 1, max: 3 });
    expect('minus disabled at the minimum', minus(w).element.disabled === true);
    w = make({ modelValue: 3, min: 1, max: 3 });
    expect('plus disabled at the maximum', plus(w).element.disabled === true);

    w = make({ modelValue: 2, min: 1, max: 3 });
    await w.find('input').setValue('10');
    expect('input clamped to the maximum', last(w) === 3);
    await w.find('input').setValue('-5');
    expect('input clamped to the minimum', last(w) === 1);
    expect('emitted value is a number', typeof last(w) === 'number');

    w = make({ modelValue: 5 });
    await minus(w).trigger('click');
    expect('default bounds 1 and 99', last(w) === 4 && !plus(w).element.disabled);
    w = make({ modelValue: 99 });
    expect('default maximum 99', plus(w).element.disabled === true);
});
finish();
