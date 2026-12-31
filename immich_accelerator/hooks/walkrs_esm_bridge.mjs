// ESM face of library_walk_shim.js: @immich/walkrs as is, except walkOrdered.
import { lstat } from 'node:fs/promises';
import * as real from 'immich-accelerator:walkrs-real';

export * from 'immich-accelerator:walkrs-real';

const BATCH = 1000;

// Same contract as walkrs: batches of { files, modified, errors }, each path
// once, in UTF-8 byte order. Immich steps through this list and the
// database's together, so the order decides what counts as missing.
//
// One difference: it throws on anything it cannot read. Immich only logs that
// and takes every file under it for missing, so the scan has to stop before
// the list reaches it.
export async function* walkOrdered(options) {
    // Immich drops import paths it cannot read before calling this.
    if (options.paths.length === 0) {
        throw stopped('no import folder of this library is readable');
    }
    const found = new Set();
    const unread = [];
    for await (const { files, errors } of real.walk(options)) {
        for (const error of errors) unread.push(error.message);
        for (const file of files) found.add(file);
    }
    if (unread.length > 0) {
        throw stopped(
            `${unread.length} could not be read: ${unread.slice(0, 3).join('; ')}. ` +
            'If a folder is never meant to be read, add it to the library\'s exclusion patterns'
        );
    }
    const paths = Array.from(found, (file) => Buffer.from(file)).sort(Buffer.compare);
    found.clear();

    for (let i = 0; i < paths.length; i += BATCH) {
        const files = paths.slice(i, i + BATCH).map(String);
        const stats = await Promise.all(files.map((file) => lstat(file).catch((error) => error)));
        const batch = { files: [], modified: [], errors: [] };
        for (const [j, stat] of stats.entries()) {
            if (!(stat instanceof Error)) {
                batch.files.push(files[j]);
                batch.modified.push(stat.mtime.getTime());
            } else if (stat.code === 'ENOENT' || stat.code === 'ENOTDIR') {
                batch.errors.push({ path: files[j], message: stat.message });
            } else {
                throw stopped(stat.message);
            }
        }
        yield batch;
    }
}

// The name keeps BullMQ from retrying: job_retry_shim.js retries forever, and
// each night's failed scan would join the others. The next scan is the retry.
function stopped(why) {
    const error = new Error(`Library scan stopped, so that nothing is trashed by mistake: ${why}`);
    error.name = 'UnrecoverableError';
    return error;
}
