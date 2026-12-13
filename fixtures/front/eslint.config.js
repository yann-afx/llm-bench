import js from '@eslint/js';
import globals from 'globals';

export default [
    js.configs.recommended,
    {
        files: ['js/**/*.js'],
        languageOptions: { ecmaVersion: 2022, sourceType: 'module', globals: globals.browser },
    },
    {
        // Scripts jQuery historiques : pas de modules, $ est global.
        files: ['js/cart.js'],
        languageOptions: { sourceType: 'script', globals: { ...globals.browser, ...globals.jquery } },
    },
];
