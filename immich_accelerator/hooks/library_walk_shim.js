// library_walk_shim.js
//
// Makes external library scans see subfolders on macOS with Immich 4.0+.
//
// Immich 4.0 scans libraries with walkOrdered() from @immich/walkrs. It opens
// each subfolder through /dev/fd/<n>, which macOS refuses with "Not a
// directory" on every filesystem. The scan then takes every file below the
// import path's top level for missing and moves it to the trash.
//
// The same module's walk(), which Immich 3 used, works on macOS. This swaps
// in a walkOrdered() built on it (walkrs_esm_bridge.mjs). Immich's files on
// disk are not modified.

'use strict';

const Module = require('module');
const path = require('path');
const { pathToFileURL } = require('url');

const BRIDGE = pathToFileURL(path.join(__dirname, 'walkrs_esm_bridge.mjs'));
const REAL = 'immich-accelerator:walkrs-real';

if (typeof Module.registerHooks === 'function') {
    Module.registerHooks({
        resolve(specifier, context, nextResolve) {
            if (specifier === REAL) {
                const real = new URL(context.parentURL).searchParams.get('real');
                return { url: real, shortCircuit: true };
            }
            const resolved = nextResolve(specifier, context);
            if (specifier !== '@immich/walkrs') return resolved;
            const url = new URL(BRIDGE);
            url.searchParams.set('real', resolved.url);
            return { url: url.href, format: 'module', shortCircuit: true };
        },
    });
} else {
    process.stderr.write(
        '[immich-accelerator] warning: this Node has no module.registerHooks; ' +
        'Immich 4.0+ library scans will miss files in subfolders\n'
    );
}
