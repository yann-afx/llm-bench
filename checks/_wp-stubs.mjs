// Minimal stubs of the @wordpress/* packages: the components do nothing, they only serve
// to find their props in the rendered tree.
const stub = (name) => Object.assign(() => null, { stubName: name });

export const useBlockProps = Object.assign((props = {}) => ({ ...props, 'data-block-props': true }),
    { save: (props = {}) => ({ ...props }) });
export const RichText = Object.assign(stub('RichText'), { Content: stub('RichText.Content') });
export const InspectorControls = stub('InspectorControls');
export const BlockControls = stub('BlockControls');
export const PanelBody = stub('PanelBody');
export const PanelRow = stub('PanelRow');
export const SelectControl = stub('SelectControl');
export const ToolbarGroup = stub('ToolbarGroup');
export const ToolbarButton = stub('ToolbarButton');
export const __ = (text, domain) => { globalThis.__i18n.push([text, domain]); return text; };
export const _x = (text, _ctx, domain) => { globalThis.__i18n.push([text, domain]); return text; };
export const sprintf = (format, ...args) => format.replace(/%s/g, () => args.shift());
export const useState = (initial) => [initial, () => {}];
export const useEffect = () => {};
export const useRef = (initial) => ({ current: initial });
export const useMemo = (fn) => fn();
export const useCallback = (fn) => fn;
export const Fragment = Symbol.for('fragment');
export const createElement = (type, props, ...children) => ({ type, props: props || {}, children: children.flat(Infinity) });
export default { createElement, Fragment, useState, useEffect, useRef, useMemo, useCallback };
