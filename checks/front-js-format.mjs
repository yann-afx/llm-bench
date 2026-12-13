import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { expect, finish, guard } from './_front.mjs';

await guard('module loaded', async () => {
    const mod = await import(pathToFileURL(join(process.cwd(), 'js/format.js')).href);
    const { formatPrice, slugify } = mod;
    expect('named exports', typeof formatPrice === 'function' && typeof slugify === 'function');
    expect('prix simple', formatPrice(1250) === '12,50 €');
    expect('thousands with a normal space', formatPrice(123456) === '1 234,56 €');
    expect('millions', formatPrice(123456789) === '1 234 567,89 €');
    expect('zero', formatPrice(0) === '0,00 €');
    expect('centimes seuls', formatPrice(5) === '0,05 €');
    expect('negative', formatPrice(-1250) === '-12,50 €');
    expect('slug simple', slugify('Hello World') === 'hello-world');
    expect('accents removed', slugify('Crème brûlée à la Française') === 'creme-brulee-a-la-francaise');
    expect('punctuation and spaces', slugify("  L'été, c'est   chaud !  ") === 'l-ete-c-est-chaud');
    expect('digits kept', slugify('PHP 8.2') === 'php-8-2');
    expect('empty string', slugify('') === '');
});
finish();
