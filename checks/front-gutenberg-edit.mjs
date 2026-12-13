import { join } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { readFileSync } from 'node:fs';
import { expect, finish, guard, req } from './_front.mjs';

const stubs = fileURLToPath(new URL('./_wp-stubs.mjs', import.meta.url));
const source = readFileSync('blocks/notice/edit.js', 'utf8');

// Habits from before block.json, to be banned.
expect('no wp.* global', !/\bwp\.(element|editor|blockEditor|components|i18n|blocks)\b/.test(source));
expect('no import of @wordpress/editor', !/from\s+['"]@wordpress\/editor['"]/.test(source));
// Every named import of a package, even spread over several `import` lines.
const imported = (pkg) => [...source.matchAll(
    new RegExp(`import\\s*\\{([^}]*)\\}\\s*from\\s*['"]${pkg}['"]`, 'g'),
)].flatMap((m) => m[1].split(',').map((s) => s.trim().split(/\s+as\s+/)[0]));
expect('useBlockProps comes from @wordpress/block-editor', imported('@wordpress/block-editor').includes('useBlockProps'));
expect('RichText comes from @wordpress/block-editor', imported('@wordpress/block-editor').includes('RichText'));
expect('SelectControl comes from @wordpress/components', imported('@wordpress/components').includes('SelectControl'));

await guard('component render', async () => {
    const esbuild = req('esbuild');
    const out = join(process.cwd(), 'blocks/notice/.edit.compiled.mjs');
    await esbuild.build({
        entryPoints: ['blocks/notice/edit.js'], outfile: out, bundle: true, format: 'esm',
        loader: { '.js': 'jsx' }, jsx: 'transform', jsxFactory: '__h', jsxFragment: '__F',
        banner: { js: `import { createElement as __h, Fragment as __F } from ${JSON.stringify(stubs)};` },
        logLevel: 'silent',
        plugins: [{
            name: 'stubs',
            setup(build) {
                build.onResolve({ filter: /^(@wordpress\/|react$|react\/)/ }, () => ({ path: stubs }));
                build.onResolve({ filter: /\.(s?css)$/ }, (args) => ({ path: args.path, namespace: 'empty' }));
                build.onLoad({ filter: /.*/, namespace: 'empty' }, () => ({ contents: '' }));
            },
        }],
    });
    globalThis.__i18n = [];
    const Edit = (await import(pathToFileURL(out).href)).default;
    expect('default export: a function', typeof Edit === 'function');
    if (typeof Edit !== 'function') return;

    const calls = [];
    const render = (attributes) => expand(Edit({ attributes, setAttributes: (a) => calls.push(a), isSelected: true, clientId: 'x' }));
    // Expands the home-made components; stops at the WordPress stubs.
    function expand(node) {
        if (Array.isArray(node)) return node.map(expand);
        if (!node || typeof node !== 'object') return node;
        if (typeof node.type === 'function' && !node.type.stubName) {
            return expand(node.type({ ...node.props, children: node.children }));
        }
        const fromProps = node.props.children === undefined ? [] : [].concat(node.props.children);
        return { ...node, children: [...node.children, ...fromProps].flat(Infinity).map(expand) };
    }
    const walk = (node, found = []) => {
        if (Array.isArray(node)) node.forEach((n) => walk(n, found));
        else if (node && typeof node === 'object') { found.push(node); walk(node.children, found); }
        return found;
    };
    const byStub = (tree, name) => walk(tree).filter((n) => n.type?.stubName === name);

    let tree = render({ content: 'Bonjour', type: 'warning' });
    const wrapper = walk(tree).find((n) => n.props['data-block-props']);
    expect('useBlockProps applied to an element', Boolean(wrapper));
    expect('classes notice and notice-warning', /\bnotice\b/.test(wrapper?.props.className || '') && /\bnotice-warning\b/.test(wrapper?.props.className || ''));

    const rich = byStub(tree, 'RichText')[0];
    expect('RichText present', Boolean(rich));
    expect('RichText: p tag', rich?.props.tagName === 'p');
    expect('RichText: value', rich?.props.value === 'Bonjour');
    rich?.props.onChange?.('Nouveau');
    expect('RichText updates content', calls.some((c) => c.content === 'Nouveau'));

    expect('InspectorControls present', byStub(tree, 'InspectorControls').length === 1);
    expect('PanelBody present', byStub(tree, 'PanelBody').length >= 1);
    const select = byStub(tree, 'SelectControl')[0];
    expect('SelectControl present', Boolean(select));
    expect('SelectControl: value', select?.props.value === 'warning');
    const values = (select?.props.options || []).map((o) => o.value).sort();
    expect('SelectControl: three options', values.join() === 'error,info,warning');
    select?.props.onChange?.('error');
    expect('SelectControl updates type', calls.some((c) => c.type === 'error'));

    expect('texts translated with the bench domain', globalThis.__i18n.length >= 4 && globalThis.__i18n.every(([, d]) => d === 'bench'));
    tree = render({ content: '', type: 'info' });
    expect('class follows the type attribute', /\bnotice-info\b/.test(walk(tree).find((n) => n.props['data-block-props'])?.props.className || ''));
});
finish();
