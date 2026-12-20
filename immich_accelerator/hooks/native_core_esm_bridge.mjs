// ESM face of heic_decode_shim.js for Immich 4.0's @immich/native-core (#225).
// The shim's resolve hook sends Immich's import here with the URL Node
// resolved for the real module; the placeholder specifier below resolves to
// that URL. Everything is re-exported as is, except the two functions Immich
// hands a file path, which read HEIF-family files whole first.
import { createRequire } from 'node:module';
import * as real from 'immich-accelerator:native-core-real';

export * from 'immich-accelerator:native-core-real';

const { wrapNativeCorePathInput } = createRequire(import.meta.url)('./heic_decode_shim.js');

export const decodeImage = wrapNativeCorePathInput(real.decodeImage);
export const imageDimensions = wrapNativeCorePathInput(real.imageDimensions);
