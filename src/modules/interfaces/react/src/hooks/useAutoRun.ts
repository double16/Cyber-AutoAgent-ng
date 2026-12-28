/**
 * useAutoRun
 *
 * Encapsulates the auto-run behavior previously inline in App.tsx.
 * Starts an assessment automatically when CLI flags are provided.
 */

import React from 'react';

interface UseAutoRunParams {
  autoRun?: boolean;
  target?: string;
  module?: string;
  objective?: string;
  maxDuration?: number;
  maxTokens?: number;
  maxCost?: number;
  provider?: string;
  model?: string;
  region?: string;
  workSelection?: string;
  ctf?: boolean;
  flagFormat?: string;
  flagLength?: number;
  appState: any;
  actions: any;
  applicationConfig: any;
  operationManager: any;
  registerTimeout: (fn: () => void, ms: number) => any;
}

export function useAutoRun({
  autoRun,
  target,
  module,
  objective,
  maxDuration,
  maxTokens,
  maxCost,
  provider,
  model,
  region,
  workSelection,
  ctf,
  flagFormat,
  flagLength,
  appState,
  actions,
  applicationConfig,
  operationManager,
  registerTimeout
}: UseAutoRunParams) {
  React.useEffect(() => {
    if (autoRun && target && module && appState.isConfigLoaded) {
      // Skip initialization flow
      actions.dismissInit();

      // Apply CLI parameter overrides to config if provided (note: requires persist function to save)
      const configUpdates: Partial<typeof applicationConfig> = {};
      if (maxDuration && maxDuration !== applicationConfig.budgetMaxDuration) {
        configUpdates.budgetMaxDuration = maxDuration;
      }
      if (maxTokens && maxTokens !== applicationConfig.budgetMaxTokens) {
        configUpdates.budgetMaxTokens = maxTokens;
      }
      if (maxCost && maxCost !== applicationConfig.budgetMaxCost) {
        configUpdates.budgetMaxCost = maxCost;
      }
      if (provider && provider !== applicationConfig.modelProvider) {
        configUpdates.modelProvider = provider as 'bedrock' | 'ollama' | 'litellm' | 'gemini';
      }
      if (model && model !== applicationConfig.modelId) {
        configUpdates.modelId = model;
      }
      if (region && region !== applicationConfig.awsRegion) {
        configUpdates.awsRegion = region;
      }
      if (workSelection && workSelection !== applicationConfig.workSelection) {
        configUpdates.workSelection = workSelection as 'auto' | 'coverage' | 'impact';
      }
      if (ctf !== undefined && ctf !== applicationConfig.ctfMode) {
        configUpdates.ctfMode = ctf;
      }
      if (flagFormat && flagFormat !== applicationConfig.flagFormat) {
        configUpdates.flagFormat = flagFormat;
      }
      if (flagLength && flagLength !== applicationConfig.flagLength) {
        configUpdates.flagLength = flagLength;
      }
      // Note: Persisting config updates would require a context method; omitted intentionally.

      // Set assessment parameters (module first to ensure correct plugin prompts/tools)
      if (module) {
        operationManager.assessmentFlowManager.processUserInput(`module ${module}`);
      }
      operationManager.assessmentFlowManager.processUserInput(`target ${target}`);
      if (objective) {
        operationManager.assessmentFlowManager.processUserInput(`objective ${objective}`);
      } else {
        // Use empty string to trigger default objective
        operationManager.assessmentFlowManager.processUserInput('');
      }

      // Start assessment execution automatically
      registerTimeout(() => {
        operationManager.startAssessmentExecution();
      }, 100); // Small delay to ensure state is set
    }
  }, [
    autoRun,
    target,
    module,
    objective,
    maxDuration,
    maxTokens,
    maxCost,
    provider,
    model,
    region,
    workSelection,
    ctf,
    flagFormat,
    flagLength,
    appState.isConfigLoaded,
    actions,
    operationManager,
    applicationConfig,
    registerTimeout
  ]);
}
