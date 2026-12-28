import {describe, expect, it} from '@jest/globals';
import {applyCtfOverrides, applyMemoryModeOverride, applyWorkSelectionOverride} from '../../../src/utils/cliConfigOverrides.js';

describe('applyMemoryModeOverride', () => {
  it('makes shared CLI scope override saved configuration', () => {
    const overrides: Record<string, unknown> = {};

    applyMemoryModeOverride(overrides, 'shared');

    expect(overrides).toEqual({memoryMode: 'shared'});
  });

  it('does not add an override when the CLI flag is absent', () => {
    const overrides: Record<string, unknown> = {};

    applyMemoryModeOverride(overrides, undefined);

    expect(overrides).toEqual({});
  });

  it('rejects unsupported memory scopes', () => {
    expect(() => applyMemoryModeOverride({}, 'auto')).toThrow(
      'Invalid memory mode: auto. Expected shared or operation.',
    );
  });
});

describe('applyWorkSelectionOverride', () => {
  it.each(['auto', 'coverage', 'impact'])('applies %s', (value) => {
    const overrides: Record<string, unknown> = {};

    applyWorkSelectionOverride(overrides, value);

    expect(overrides).toEqual({workSelection: value});
  });

  it('does not add an override when the CLI flag is absent', () => {
    const overrides: Record<string, unknown> = {};

    applyWorkSelectionOverride(overrides, undefined);

    expect(overrides).toEqual({});
  });

  it('rejects unsupported work selections', () => {
    expect(() => applyWorkSelectionOverride({}, 'bogus')).toThrow(
      'Invalid work selection: bogus. Expected auto, coverage, or impact.',
    );
  });
});

describe('applyCtfOverrides', () => {
  it('applies --ctf, --flag-format and --flag-length', () => {
    const overrides: Record<string, unknown> = {};

    applyCtfOverrides(overrides, true, 'ZZ-\\d+', 6);

    expect(overrides).toEqual({ctfMode: true, flagFormat: 'ZZ-\\d+', flagLength: 6});
  });

  it('does not add overrides when the CLI flags are absent', () => {
    const overrides: Record<string, unknown> = {};

    applyCtfOverrides(overrides, undefined, undefined, undefined);

    expect(overrides).toEqual({});
  });

  it('rejects an empty flag format and a non-positive flag length', () => {
    expect(() => applyCtfOverrides({}, undefined, '  ', undefined)).toThrow('Invalid flag format');
    expect(() => applyCtfOverrides({}, undefined, undefined, 0)).toThrow('Invalid flag length');
  });
});
