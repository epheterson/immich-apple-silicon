// ESM face of library_walk_shim.js: @immich/walkrs as is, except walkOrdered.
import { lstat } from 'node:fs/promises';
import * as real from 'immich-accelerator:walkrs-real';

export * from 'immich-accelerator:walkrs-real';

const BATCH = 1000;

// Same contract as walkrs: batches of { files, modified, errors }, each path
// once, in UTF-8 byte order. Immich steps through this list and the
// database's together, so the order decides what counts as missing.
export async function* walkOrdered(options) {
    const found = new Set();
    for await (const { files, errors } of real.walk(options)) {
        if (errors.length > 0) yield { files: [], modified: [], errors };
        for (const file of files) found.add(file);
    }
    const paths = Array.from(found, (file) => Buffer.from(file)).sort(Buffer.compare);
    found.clear();

    for (let i = 0; i < paths.length; i += BATCH) {
        const files = paths.slice(i, i + BATCH).map(String);
        const stats = await Promise.all(files.map((file) => lstat(file).catch((error) => error)));
        const batch = { files: [], modified: [], errors: [] };
        for (const [j, stat] of stats.entries()) {
            if (stat instanceof Error) {
                batch.errors.push({ path: files[j], message: stat.message });
            } else {
                batch.files.push(files[j]);
                batch.modified.push(stat.mtime.getTime());
            }
        }
        yield batch;
    }
}
