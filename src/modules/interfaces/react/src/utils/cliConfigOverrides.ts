import type {Config} from '../contexts/ConfigContext.js';

/** Apply the memory scope supplied on the React CLI command line. */
export function applyMemoryModeOverride(
  configOverrides: Partial<Config>,
  memoryMode: string | undefined,
): void {
  if (memoryMode === undefined) return;

  if (memoryMode !== 'shared' && memoryMode !== 'operation') {
    throw new Error(`Invalid memory mode: ${memoryMode}. Expected shared or operation.`);
  }

  configOverrides.memoryMode = memoryMode;
}

/** Apply the CTF mode and flag configuration supplied on the React CLI command line. */
export function applyCtfOverrides(
  configOverrides: Partial<Config>,
  ctf: boolean | undefined,
  flagFormat: string | undefined,
  flagLength: number | undefined,
): void {
  if (ctf !== undefined) {
    configOverrides.ctfMode = ctf;
  }
  if (flagFormat !== undefined) {
    if (!flagFormat.trim()) {
      throw new Error('Invalid flag format: value must be a non-empty regular expression.');
    }
    configOverrides.flagFormat = flagFormat;
  }
  if (flagLength !== undefined) {
    if (!Number.isInteger(flagLength) || flagLength < 1) {
      throw new Error(`Invalid flag length: ${flagLength}. Expected a positive integer.`);
    }
    configOverrides.flagLength = flagLength;
  }
}

/** Apply the next-task direction supplied on the React CLI command line. */
export function applyWorkSelectionOverride(
  configOverrides: Partial<Config>,
  workSelection: string | undefined,
): void {
  if (workSelection === undefined) return;

  if (workSelection !== 'auto' && workSelection !== 'coverage' && workSelection !== 'impact') {
    throw new Error(`Invalid work selection: ${workSelection}. Expected auto, coverage, or impact.`);
  }

  configOverrides.workSelection = workSelection;
}
