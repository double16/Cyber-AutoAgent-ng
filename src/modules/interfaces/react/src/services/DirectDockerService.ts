/**
 * Direct Docker Execution Service
 * 
 * Provides high-performance Docker container execution for Cyber-AutoAgent assessments.
 * Features real-time event streaming with structured JSON event parsing from container stdout.
 * Eliminates WebSocket overhead by parsing events directly from Docker's stdout stream.
 * 
 * Key Features:
 * - Real-time streaming of assessment progress and tool outputs
 * - Structured event parsing with automatic grouping and buffering
 * - Error handling and container lifecycle management
 * - Full AWS credential and environment variable support
 * 
 * Event Flow: Docker Container → stdout → Event Parser → React Components
 * 
 * @author Cyber-AutoAgent Team
 * @since v0.1.4
 */

import { EventEmitter } from 'events';
import Dockerode from 'dockerode';
import { Transform } from 'stream';
import * as fs from 'fs';
import * as path from 'path';
import { execSync } from 'child_process';
import { AssessmentParams } from '../types/Assessment.js';
import { Config } from '../contexts/ConfigContext.js';
import { ContainerManager, DeploymentMode } from './ContainerManager.js';
import { createLogger } from '../utils/logger.js';
import { flattenEnvironment } from '../utils/env.js';
import { resolveHttpProxyEnvironment } from '../utils/httpProxy.js';
import {
  CyberEventStreamParserState,
  emitStatusEvents,
  processCyberEventStreamChunk,
} from './events/cyberEventStreamParser.js';

/**
 * Sanitize target name for filesystem use (matches Python agent logic)
 * Removes/replaces characters that could cause filesystem issues
 */
function sanitizeTargetName(target: string): string {
  return target
    .replace(/https?:\/\//g, '')  // Remove protocol
    .replace(/[\/\\:*?"<>|]/g, '_')  // Replace invalid chars
    .replace(/\s+/g, '_')  // Replace spaces
    .replace(/_+/g, '_')  // Collapse multiple underscores
    .replace(/^_|_$/g, '');  // Trim underscores
}

function uniquePaths(paths: string[]): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const candidate of paths) {
    if (!candidate) continue;
    const resolved = path.resolve(candidate);
    if (seen.has(resolved)) continue;
    seen.add(resolved);
    result.push(resolved);
  }
  return result;
}

function isExistingDirectory(candidate: string): boolean {
  try {
    return fs.existsSync(candidate) && fs.statSync(candidate).isDirectory();
  } catch {
    return false;
  }
}

/**
 * Get Docker connection options from the current docker context
 * Supports alternate docker providers by detecting the socket/host from docker context
 * @returns Dockerode connection options
 */
function getDockerConnectionOptions(): Dockerode.DockerOptions {
  try {
    // Get the current docker context
    const currentContext = execSync('docker context show', { encoding: 'utf8' }).trim();

    // Get full context info as JSON
    const contextInfo = JSON.parse(
      execSync(`docker context inspect ${currentContext}`, { encoding: 'utf8' })
    )[0];

    // Extract socket or host
    const endpoint = contextInfo?.Endpoints?.docker?.Host;

    if (!endpoint) {
      // If no endpoint found, fall back to default
      return {};
    }

    // Normalize path if it's a unix socket
    if (endpoint.startsWith('unix://')) {
      return { socketPath: endpoint.replace('unix://', '') };
    } else {
      return { host: endpoint };
    }
  } catch (error) {
    // If docker context commands fail, fall back to default dockerode behavior
    return {};
  }
}

/**
 * DirectDockerService - Docker container execution service
 * 
 * Manages the complete lifecycle of Cyber-AutoAgent Docker containers with
 * error handling, event streaming, and AWS integration.
 * 
 * @extends EventEmitter
 * @emits 'event' - Parsed structured events from container stdout
 * @emits 'started' - Container execution has begun
 * @emits 'complete' - Assessment has completed successfully
 * @emits 'stopped' - Container was stopped or cancelled
 * @emits 'error' - Execution error occurred
 */
const logger = createLogger('DirectDockerService');
export class DirectDockerService extends EventEmitter {
  private autoExecuteSent: boolean = false;
  private readonly dockerClient: Dockerode;
  private activeContainer?: Dockerode.Container;
  // If true, we started the container and should manage its lifecycle
  private activeContainerOwner: boolean = false;
  private containerStream?: any;
  private isExecutionActive = false;
  private streamEventBuffer = '';
  private discardingTruncatedEvent = false;
  private abortController?: AbortController;
  private activeExec?: Dockerode.Exec;
  private activeExecRunId?: string;
  // Track when backend signals operation completion to avoid premature "complete"
  private seenOperationComplete = false;
  // Auto-confirm interactive handoffs when configured (maps to BYPASS_TOOL_CONSENT)
  private autoConfirm = true;
  // Raw tool stdout buffering (guarded) for cases where backend doesn't emit consolidated tool_output events
  private inToolExecution = false;
  private toolOutputBuffer = '';
  private sawBackendToolOutput = false;
  private lastToolHadBackendOutput = false;
  private _currentToolName: string | undefined = undefined;
  private pendingTimers = new Set<NodeJS.Timeout>();
  private eventParser?: Transform;
  private bufferedStartupEvents: any[] = [];
  private startupEventConsumerAttached = false;

  /**
   * Initialize the Docker service with connection to Docker daemon
   * Automatically detects docker context for alternate docker providers
   */
  constructor() {
    super();
    this.dockerClient = new Dockerode(getDockerConnectionOptions());
  }

  drainBufferedStartupEvents(): any[] {
    const events = this.bufferedStartupEvents;
    this.bufferedStartupEvents = [];
    return events;
  }

  markStartupEventConsumerAttached(): void {
    this.startupEventConsumerAttached = true;
  }

  private emitParsedEvent(event: any): void {
    if (!this.startupEventConsumerAttached && [
      'tool_discovery_start',
      'tool_available',
      'tool_unavailable',
      'environment_ready',
    ].includes(event?.type)) {
      this.bufferedStartupEvents.push(event);
    }
    this.emit('event', event);
  }

  private scheduleTimer(callback: () => void, delayMs: number): NodeJS.Timeout {
    const timer = setTimeout(() => {
      this.pendingTimers.delete(timer);
      callback();
    }, delayMs) as NodeJS.Timeout;
    this.pendingTimers.add(timer);
    return timer;
  }

  private clearPendingTimers(): void {
    for (const timer of this.pendingTimers) {
      clearTimeout(timer);
    }
    this.pendingTimers.clear();
  }

  private releaseContainerStream(destroy = false): void {
    const stream = this.containerStream;
    const parser = this.eventParser;

    if (stream && parser) {
      try {
        stream.unpipe?.(parser);
      } catch {}
    }

    if (parser) {
      try {
        parser.removeAllListeners();
        parser.destroy?.();
      } catch {}
      this.eventParser = undefined;
    }

    if (stream) {
      try {
        stream.removeAllListeners?.();
        if (destroy) {
          stream.destroy?.();
        }
      } catch {}
      this.containerStream = undefined;
    }
  }

  /**
   * Execute assessment directly via Docker
   */
  async executeAssessment(
    params: AssessmentParams,
    config: Config
  ): Promise<void> {
    if (this.isExecutionActive) {
      throw new Error('Assessment already running');
    }

    // Reset per-run state to ensure clean behavior when reusing the service in the same app session
    this.resetSessionState();
    this.isExecutionActive = true;
    this.abortController = new AbortController();

    try {
      // Validate params before proceeding
      if (!params || !params.module || !params.target) {
        const error = new Error(`Invalid assessment parameters: ${JSON.stringify(params)}`);
        throw error;
      }
      
      // Build command arguments
      // Pass module explicitly to enable module-specific prompts and tools
      const objective = params.objective || `Perform ${params.module.replace('_', ' ')} assessment`;
      
      // Initialize environment variables - always pass objective via env to avoid escaping issues
      let env: string[] = [`CYBER_OBJECTIVE=${objective}`];
      const resolvedRegion =
        config.awsRegion ||
        process.env.AWS_REGION ||
        process.env.AWS_REGION_NAME ||
        process.env.AWS_DEFAULT_REGION ||
        'us-east-1';
      
      // Decide auto-confirm behavior from config (default true when confirmations are disabled)
      this.autoConfirm = !(config.confirmations === true);
      
      const args = [
        // Note: --service-mode will be added later ONLY for new containers, not for docker exec
        '--module', params.module,
        '--objective', 'via environment',  // Placeholder, actual value comes from env
        '--target', params.target,
        '--max-duration', String(config.budgetMaxDuration),
        '--provider', config.modelProvider || 'bedrock',
        '--memory-mode', config.memoryMode || 'operation',
      ];

      if (config.workSelection) {
        args.push('--work-selection', config.workSelection);
      }
      if (config.ctfMode) {
        args.push('--ctf');
      }
      if (config.flagFormat) {
        args.push('--flag-format', config.flagFormat);
      }
      if (config.flagLength) {
        args.push('--flag-length', String(config.flagLength));
      }

      if (config.budgetMaxTokens) {
        args.push('--max-tokens', String(config.budgetMaxTokens));
      }
      if (config.budgetMaxCost) {
        args.push('--max-cost', String(config.budgetMaxCost));
      }

      if (params.continueOperation === true || params.continueOperation === "") {
        args.push('--continue');
      } else if (params.continueOperation) {
        args.push('--continue', params.continueOperation);
      }
      if (params.resetFailed) {
        args.push('--reset-failed');
      }
      if (params.resetPhases) {
        args.push('--reset-phases', params.resetPhases);
      }

      if (params.reportOnly === true || params.reportOnly === "") {
        args.push('--report');
      } else if (params.reportOnly) {
        args.push('--report', params.reportOnly);
      }
      if (params.evaluateOnly === true || params.evaluateOnly === "") {
        args.push('--evaluate');
      } else if (params.evaluateOnly) {
        args.push('--evaluate', params.evaluateOnly);
      }
      if (params.operationId) args.push('--operation-id', params.operationId);
      if (params.credentialRotationRequestId) args.push('--credential-rotation-request', params.credentialRotationRequestId);

      if (config.modelId) {
        args.push('--model', config.modelId);
      }

      if (config.awsRegion) {
        args.push('--region', config.awsRegion);
      }

      // Output directory and memory persistence
      args.push('--output-dir', '/app/outputs');
      args.push('--keep-memory');  // Always keep memory for continuity
      
      const outputPath = path.resolve(config.outputDir || './outputs');

      // Ensure output directory exists
      if (!fs.existsSync(outputPath)) {
        fs.mkdirSync(outputPath, { recursive: true });
      }

      // Add standard environment variables
      env.push(
        'PYTHONUNBUFFERED=1', // Disable Python output buffering for real-time streaming
        `BYPASS_TOOL_CONSENT=${config.confirmations ? 'false' : 'true'}`,
        'CYBER_UI_MODE=react',
        'CYBERAGENT_NO_BANNER=true',
        `DEV=${config.verbose ? 'true' : 'false'}`,
      );
      if (config.assessmentCredentialsJson) {
        env.push(`CYBER_ASSESSMENT_CREDENTIALS=${config.assessmentCredentialsJson}`);
      }

      // Provider and model configuration
      // ConfigManager reads from these env vars, not just command-line args
      if (config.modelProvider) {
        env.push(`CYBER_AGENT_PROVIDER=${config.modelProvider}`);
      }
      if (config.modelId) {
        env.push(`CYBER_AGENT_LLM_MODEL=${config.modelId}`);
      }
      if (config.bugBountyHeaders && Object.keys(config.bugBountyHeaders).length > 0) {
        env.push(`CYBER_BUG_BOUNTY_HEADERS=${JSON.stringify(config.bugBountyHeaders)}`);
      }
      if (config.rateLimitTokensPerMinute) {
        env.push(`CYBER_RATE_LIMIT_TOKENS_PER_MIN=${config.rateLimitTokensPerMinute}`);
      }
      if (config.rateLimitRequestsPerMinute) {
        env.push(`CYBER_RATE_LIMIT_REQ_PER_MIN=${config.rateLimitRequestsPerMinute}`);
      }
      if (config.rateLimitConcurrency) {
        env.push(`CYBER_RATE_LIMIT_MAX_CONCURRENT=${config.rateLimitConcurrency}`);
      }

      // AWS credentials
      if (config.awsAccessKeyId && config.awsSecretAccessKey) {
        env.push(`AWS_ACCESS_KEY_ID=${config.awsAccessKeyId}`);
        env.push(`AWS_SECRET_ACCESS_KEY=${config.awsSecretAccessKey}`);
      }

      if (config.awsSessionToken) {
        env.push(`AWS_SESSION_TOKEN=${config.awsSessionToken}`);
      }

      if (config.awsBearerToken) {
        env.push(`AWS_BEARER_TOKEN_BEDROCK=${config.awsBearerToken}`);
      }

      if (resolvedRegion) {
        env.push(`AWS_DEFAULT_REGION=${resolvedRegion}`);
        env.push(`AWS_REGION=${resolvedRegion}`);
        env.push(`AWS_REGION_NAME=${resolvedRegion}`);
      }

      if (config.awsProfile) {
        env.push(`AWS_PROFILE=${config.awsProfile}`);
        env.push(`AWS_DEFAULT_PROFILE=${config.awsProfile}`);
      }

      if (config.awsRoleArn) {
        env.push(`AWS_ROLE_ARN=${config.awsRoleArn}`);
        env.push(`AWS_ROLE_NAME=${config.awsRoleArn}`);
      }

      if (config.awsSessionName) {
        env.push(`AWS_ROLE_SESSION_NAME=${config.awsSessionName}`);
      }

      if (config.awsWebIdentityTokenFile) {
        env.push(`AWS_WEB_IDENTITY_TOKEN_FILE=${config.awsWebIdentityTokenFile}`);
      }

      if (config.awsStsEndpoint) {
        env.push(`AWS_STS_ENDPOINT=${config.awsStsEndpoint}`);
      }

      if (config.awsExternalId) {
        env.push(`AWS_EXTERNAL_ID=${config.awsExternalId}`);
      }

      if (config.sagemakerBaseUrl) {
        env.push(`SAGEMAKER_BASE_URL=${config.sagemakerBaseUrl}`);
      }

      // Ollama configuration
      if (config.ollamaHost) {
        env.push(`OLLAMA_HOST=${config.ollamaHost}`);
      }
      if (config.ollamaContextLength) {
        env.push(`OLLAMA_CONTEXT_LENGTH=${config.ollamaContextLength}`);
      }
      if (config.ollamaTimeout) {
        env.push(`OLLAMA_TIMEOUT=${config.ollamaTimeout}`);
      }
      if (config.ollamaKeepAlive) {
        env.push(`OLLAMA_KEEP_ALIVE=${config.ollamaKeepAlive}`);
      }

      // LiteLLM configuration
      if (config.openaiApiKey) {
        env.push(`OPENAI_API_KEY=${config.openaiApiKey}`);
      }
      if (config.anthropicApiKey) {
        env.push(`ANTHROPIC_API_KEY=${config.anthropicApiKey}`);
      }
      if (config.geminiApiKey) {
        env.push(`GEMINI_API_KEY=${config.geminiApiKey}`);
      }
      if (config.xaiApiKey) {
        env.push(`XAI_API_KEY=${config.xaiApiKey}`);
      }
      if (config.cohereApiKey) {
        env.push(`COHERE_API_KEY=${config.cohereApiKey}`);
      }
      if (config.azureApiKey) {
        env.push(`AZURE_API_KEY=${config.azureApiKey}`);
        env.push(`AZURE_OPENAI_API_KEY=${config.azureApiKey}`); 
      }
      if (config.azureApiBase) {
        env.push(`AZURE_API_BASE=${config.azureApiBase}`);
        env.push(`AZURE_OPENAI_ENDPOINT=${config.azureApiBase}`); 
      }
      if (config.azureApiVersion) {
        env.push(`AZURE_API_VERSION=${config.azureApiVersion}`);
        env.push(`OPENAI_API_VERSION=${config.azureApiVersion}`); 
      }
      if (config.llmApiBase !== undefined) env.push(`CYBER_AGENT_LLM_API_BASE=${config.llmApiBase ?? ''}`);
      if (config.llmApiKey !== undefined) env.push(`CYBER_AGENT_LLM_API_KEY=${config.llmApiKey ?? ''}`);
      if (config.embeddingProvider !== undefined) env.push(`CYBER_AGENT_EMBEDDING_PROVIDER=${config.embeddingProvider ?? ''}`);
      if (config.embeddingApiBase !== undefined) env.push(`CYBER_AGENT_EMBEDDING_API_BASE=${config.embeddingApiBase ?? ''}`);
      if (config.embeddingApiKey !== undefined) env.push(`CYBER_AGENT_EMBEDDING_API_KEY=${config.embeddingApiKey ?? ''}`);
      if (config.embeddingDimensions !== undefined) env.push(`CYBER_AGENT_EMBEDDING_DIMENSIONS=${config.embeddingDimensions ?? ''}`);
      if (config.embeddingModel) {
        env.push(`CYBER_AGENT_EMBEDDING_MODEL=${config.embeddingModel}`);
      }
      if (config.maxTokens) {
        env.push(`MAX_TOKENS=${config.maxTokens}`);
      }
      if (config.temperature !== undefined) {
        env.push(`CYBER_AGENT_TEMPERATURE=${config.temperature}`);
      }
      if (config.topP !== undefined) {
        env.push(`CYBER_AGENT_TOP_P=${config.topP}`);
      }
      if (config.thinkingBudget) {
        env.push(`THINKING_BUDGET=${config.thinkingBudget}`);
      }
      if (config.reasoningEffort) {
        env.push(`REASONING_EFFORT=${config.reasoningEffort}`);
      }
      if (config.reasoningVerbosity) {
        env.push(`REASONING_VERBOSITY=${config.reasoningVerbosity}`);
      }
      if (config.maxCompletionTokens) {
        env.push(`MAX_COMPLETION_TOKENS=${config.maxCompletionTokens}`);
      }

      // Model Configuration - pass separate models from config
      if (config.swarmModel) {
        env.push(`CYBER_AGENT_SWARM_MODEL=${config.swarmModel}`);
      }
      if (config.evaluationModel) {
        env.push(`CYBER_AGENT_EVALUATION_MODEL=${config.evaluationModel}`);
      }
      if (config.qdrantUrl) env.push(`QDRANT_URL=${config.qdrantUrl}`);
      if (config.qdrantApiKey) env.push(`QDRANT_API_KEY=${config.qdrantApiKey}`);

      // MCP Servers
      if (config.mcp.enabled && config.mcp.connections) {
        env.push("CYBER_MCP_ENABLED=true")
        env.push(`CYBER_MCP_CONNECTIONS=${JSON.stringify(config.mcp.connections)}`)
      }

      // Context Management
      if (config.conversationWindow !== undefined) {
        env.push(`CYBER_CONVERSATION_WINDOW=${config.conversationWindow}`);
      }
      if (config.conversationPreserveFirst !== undefined) {
        env.push(`CYBER_CONVERSATION_PRESERVE_FIRST=${config.conversationPreserveFirst}`);
      }
      if (config.conversationPreserveLast !== undefined) {
        env.push(`CYBER_CONVERSATION_PRESERVE_LAST=${config.conversationPreserveLast}`);
      }
      if (config.toolMaxResultChars !== undefined) {
        env.push(`CYBER_TOOL_MAX_RESULT_CHARS=${config.toolMaxResultChars}`);
      }
      if (config.toolArtifactThreshold !== undefined) {
        env.push(`CYBER_TOOL_RESULT_ARTIFACT_THRESHOLD=${config.toolArtifactThreshold}`);
      }

      // Debug logging: what we're about to send to Docker
      const maskEnv = (vars: string[]) => {
        const SENSITIVE = new Set([
          'AWS_SECRET_ACCESS_KEY', 'AWS_BEARER_TOKEN_BEDROCK', 'AWS_SESSION_TOKEN', 'AWS_EXTERNAL_ID',
          'OPENAI_API_KEY', 'CYBER_AGENT_LLM_API_KEY', 'CYBER_AGENT_EMBEDDING_API_KEY',
          'ANTHROPIC_API_KEY', 'GEMINI_API_KEY', 'XAI_API_KEY', 'COHERE_API_KEY',
          'AZURE_API_KEY', 'LANGFUSE_SECRET_KEY'
        ]);
        const out: Record<string, string> = {};
        for (const e of vars) {
          const idx = e.indexOf('=');
          if (idx > 0) {
            const k = e.slice(0, idx);
            const v = e.slice(idx + 1);
            out[k] = SENSITIVE.has(k) ? '***' : v;
          }
        }
        return out;
      };

      // Get deployment mode for configuration and messaging decisions
      const deploymentManager = ContainerManager.getInstance();
      const currentDeploymentMode = await deploymentManager.getCurrentMode();
      
      // Observability settings from config - respects user configuration in all deployment modes
      env.push(`ENABLE_OBSERVABILITY=${config.observability ? 'true' : 'false'}`);
      
      if (config.observability) {
        // Inform user about observability based on deployment mode
        if (currentDeploymentMode === 'single-container') {
          this.emit('event', {
            type: 'output',
            content: '[Observability] Enabled for single-container mode (external Langfuse required)',
            timestamp: Date.now()
          });
        } else if (currentDeploymentMode === 'full-stack') {
          this.emit('event', {
            type: 'output',
            content: '[Observability] Enabled with full observability stack',
            timestamp: Date.now()
          });
        }
        
        // Smart Langfuse host configuration:
        // 1. If langfuseHostOverride is true, always use the configured host
        // 2. If host is not localhost/default, use it (custom deployment)
        // 3. Otherwise, let container auto-detect (Docker vs localhost)
        if (config.langfuseHostOverride || 
            (config.langfuseHost && 
             config.langfuseHost !== 'http://localhost:3000' && 
             !config.langfuseHost.includes('localhost:3000'))) {
          env.push(`LANGFUSE_HOST=${config.langfuseHost}`);
          this.emit('event', {
            type: 'output',
            content: `[Observability] Using configured Langfuse host: ${config.langfuseHost}`,
            timestamp: Date.now()
          });
        } else {
          this.emit('event', {
            type: 'output',
            content: '[Observability] Using container auto-detection for Langfuse host',
            timestamp: Date.now()
          });
        }
        
        env.push(`LANGFUSE_PUBLIC_KEY=${config.langfusePublicKey || 'cyber-public'}`);
        env.push(`LANGFUSE_SECRET_KEY=${config.langfuseSecretKey || 'cyber-secret'}`);
        
        if (config.enableLangfusePrompts) {
          env.push(`ENABLE_LANGFUSE_PROMPTS=true`);
          env.push(`LANGFUSE_PROMPT_LABEL=${config.langfusePromptLabel || 'production'}`);
          env.push(`LANGFUSE_PROMPT_CACHE_TTL=${config.langfusePromptCacheTTL || 300}`);
        }
      } else {
        // User disabled observability - respect their choice
        this.emit('event', {
          type: 'output',
          content: `[Observability] Disabled by user configuration in ${currentDeploymentMode} mode`,
          timestamp: Date.now()
        });
      }

      // Phoenix observability settings from config (opt-in)
      env.push(`ENABLE_PHOENIX=${config.phoenixObservability ? 'true' : 'false'}`);
      if (config.phoenixObservability) {
        if (config.phoenixHost) {
          env.push(`PHOENIX_HOST=${config.phoenixHost}`);
        }
        env.push(`PHOENIX_PROJECT_NAME=${config.phoenixProjectName || 'cyber-autoagent'}`);
        if (config.phoenixApiKey) {
          env.push(`PHOENIX_API_KEY=${config.phoenixApiKey}`);
        }
        this.emit('event', {
          type: 'output',
          content: '[Observability] Enabled Phoenix trace export',
          timestamp: Date.now()
        });
      } else {
        this.emit('event', {
          type: 'output',
          content: '[Observability] Phoenix disabled by user configuration',
          timestamp: Date.now()
        });
      }

      // Evaluation settings from config
      env.push(`ENABLE_AUTO_EVALUATION=${config.autoEvaluation ? 'true' : 'false'}`);
      if (config.autoEvaluation) {
        if (config.evaluationModel) {
          env.push(`RAGAS_EVALUATOR_MODEL=${config.evaluationModel}`);
        }
        env.push(`EVALUATION_BATCH_SIZE=${config.evaluationBatchSize || 5}`);
        // LLM-driven evaluation tunables (ensure container sees the same values as local Python)
        if (config.minToolCalls !== undefined) env.push(`EVAL_MIN_TOOL_CALLS=${config.minToolCalls}`);
        if (config.minEvidence !== undefined) env.push(`EVAL_MIN_EVIDENCE=${config.minEvidence}`);
        if (config.evalMaxWaitSecs !== undefined) env.push(`EVALUATION_MAX_WAIT_SECS=${config.evalMaxWaitSecs}`);
        if (config.evalPollIntervalSecs !== undefined) env.push(`EVALUATION_POLL_INTERVAL_SECS=${config.evalPollIntervalSecs}`);
        if (config.evalSummaryMaxChars !== undefined) env.push(`EVAL_SUMMARY_MAX_CHARS=${config.evalSummaryMaxChars}`);
      }

      // Merge user-provided environment overrides (flattened)
      const envMap = new Map<string, string>();
      for (const entry of env) {
        const idx = entry.indexOf('=');
        if (idx > 0) {
          const key = entry.slice(0, idx);
          const value = entry.slice(idx + 1);
          envMap.set(key, value);
        }
      }

      // Pricing overrides: allow user to specify model-specific pricing via config.modelPricing
      try {
        const modelId = config.modelId;
        const pricingTable = (config as any)?.modelPricing as Record<string, any> | undefined;
        const p = modelId && pricingTable ? pricingTable[modelId] : undefined;
        if (p && typeof p === 'object') {
          if (p.inputCostPer1k !== undefined && p.inputCostPer1k !== null) {
            envMap.set('CYBER_AGENT_PRICING_INPUT', String(p.inputCostPer1k / 1000.0));
          }
          if (p.outputCostPer1k !== undefined && p.outputCostPer1k !== null) {
            envMap.set('CYBER_AGENT_PRICING_OUTPUT', String(p.outputCostPer1k / 1000.0));
          }
          if (p.cacheReadCostPer1k !== undefined && p.cacheReadCostPer1k !== null) {
            envMap.set('CYBER_AGENT_PRICING_CACHE_READ', String(p.cacheReadCostPer1k / 1000.0));
          }
          if (p.cacheWriteCostPer1k !== undefined && p.cacheWriteCostPer1k !== null) {
            envMap.set('CYBER_AGENT_PRICING_CACHE_WRITE', String(p.cacheWriteCostPer1k / 1000.0));
          }
        }
      } catch {
        // Non-fatal: ignore malformed pricing config
      }

      const userEnvironment = flattenEnvironment(config.environment as any);
      for (const [key, value] of Object.entries(userEnvironment)) {
        if (value !== undefined) {
          envMap.set(key, value);
        }
      }
      for (const [key, value] of Object.entries(resolveHttpProxyEnvironment(config.httpProxy))) {
        envMap.set(key, value);
      }
      env = Array.from(envMap.entries()).map(([key, value]) => `${key}=${value}`);

      logger.info('Docker exec plan', {
        args,
        env: maskEnv(env),
        target: params.target,
        module: params.module,
        mode: await ContainerManager.getInstance().getCurrentMode()
      });

      // Prefer re-using the long-lived service container when available.
      // CYBER_DOCKER_REUSE defaults to true; set to `false` to force ad-hoc containers.
      const reuseEnv = process.env.CYBER_DOCKER_REUSE;
      const ENABLE_SERVICE_CONTAINER_REUSE = reuseEnv !== 'false'
        && (currentDeploymentMode === 'single-container' || currentDeploymentMode === 'full-stack');
      
      if (ENABLE_SERVICE_CONTAINER_REUSE) {
        const serviceContainer = await this.findServiceContainer();

        if (serviceContainer) {
          this.emit('event', {
            type: 'output',
            content: '◆ Reusing existing service container (docker exec)',
            timestamp: Date.now()
          });
          logger.info('Exec into existing service container', { name: 'cyber-autoagent' });

          await this.execIntoContainer(serviceContainer, args, env, currentDeploymentMode);
          return;
        }
      }

      // Create a new ad-hoc container for the assessment
      const dockerImage = process.env.CYBER_DOCKER_IMAGE || config.dockerImage || 'cyber-autoagent:latest';
      let dockerNetwork = process.env.CYBER_DOCKER_NETWORK || 'bridge';

      // If running in full-stack mode, attempt to infer compose network from a stack container
      if (!process.env.CYBER_DOCKER_NETWORK && currentDeploymentMode === 'full-stack') {
        const inferred = await this.inferComposeNetworkFrom('cyber-langfuse');
        if (inferred) {
          dockerNetwork = inferred;
          this.emit('event', {
            type: 'output',
            content: `◆ Using compose network for ad-hoc container: ${dockerNetwork}`,
            timestamp: Date.now()
          });
        }
      }

      const binds = this.buildAdHocContainerBinds(outputPath);

      logger.info('Creating ad-hoc container', { image: dockerImage, network: dockerNetwork, binds, args, env: maskEnv(env) });
      this.activeContainer = await this.dockerClient.createContainer({
        Image: dockerImage,
        // Override the entrypoint to run the Python agent directly so we emit structured events
        Entrypoint: ['python', '/app/src/cyberautoagent.py'],
        Cmd: args,
        Env: env,
        AttachStdout: true,
        AttachStderr: true,
        AttachStdin: true,
        Tty: true,  // Enable TTY for interactive tools
        OpenStdin: true,
        StdinOnce: false,
        User: 'root',
        HostConfig: {
          AutoRemove: true,
          NetworkMode: dockerNetwork,
          Binds: binds,
          CapAdd: ['NET_RAW','NET_ADMIN','SYS_PTRACE']
        },
        WorkingDir: '/app',
      });
      this.activeContainerOwner = true;

      // Emit preflight details before attaching streams
      this.scheduleTimer(() => {
        this.emit('event', { type: 'output', content: '▶ Preflight checks', timestamp: Date.now() });
        this.emit('event', { type: 'output', content: `✓ Execution mode: Docker (${currentDeploymentMode})`, timestamp: Date.now() });
        this.emit('event', { type: 'output', content: `✓ Docker image: ${dockerImage}`, timestamp: Date.now() });
        this.emit('event', { type: 'output', content: `✓ Output directory mount: ${outputPath} -> /app/outputs`, timestamp: Date.now() });
        this.emit('event', { type: 'output', content: `✓ Network: ${dockerNetwork}`, timestamp: Date.now() });
        this.emit('event', { type: 'output', content: `✓ Provider: ${config.modelProvider || 'unknown'} (${config.modelId || 'default-model'})`, timestamp: Date.now() });
      }, 900);

      // Attach to container streams
      const stream = await this.activeContainer.attach({
        stream: true,
        stdin: true,
        stdout: true,
        stderr: true,
      });
      
      // Store stream for sending user input
      this.containerStream = stream;

      // Create event parser
      const eventParser = new Transform({
        transform: (chunk, encoding, callback) => {
          this.parseEvents(chunk.toString());
          callback();
        },
      });
      this.eventParser = eventParser;

      // Handle stream - With Tty:true, stream is NOT multiplexed
      // We get a single stream, not separate stdout/stderr
      // So we pipe directly to the parser instead of using demuxStream
      stream.pipe(eventParser);
      
      // Consume the stream to trigger transform function
      eventParser.on('data', () => {});
      
      eventParser.on('error', (error) => {
        // Emit parser errors as events instead of console.error
        this.emit('event', {
          type: 'output',
          content: `Event parser error: ${error}`,
          timestamp: Date.now()
        });
      });
      
      stream.on('error', (error) => {
        // Emit stream errors as events instead of console.error
        this.emit('event', {
          type: 'output',
          content: `Stream error: ${error}`,
          timestamp: Date.now()
        });
      });
      
      stream.on('end', () => {
        this.isExecutionActive = false;
        this.abortController = undefined;
        this.clearPendingTimers();
        // Clear stream buffer to prevent stale prompt detection
        this.streamEventBuffer = '';
        this.discardingTruncatedEvent = false;
        this.releaseContainerStream(false);
        this.activeContainer = undefined;
        this.activeContainerOwner = false;
        // Only emit "complete" when backend signaled finalization.
        if (this.seenOperationComplete) this.emit('complete');
        else this.emit('stopped');
      });
      
      // Handle abort signal
      this.abortController.signal.addEventListener('abort', () => {
        this.stop();
      });

      // Use the same deployment mode already retrieved earlier
      const deploymentMode = currentDeploymentMode;
      
      // Emit startup thinking indicator BEFORE any output so the UI shows animation immediately
      this.emit('event', {
        type: 'thinking',
        context: 'startup',
        startTime: Date.now(),
        metadata: {
          message: deploymentMode === 'local-cli'
            ? 'Preparing Python security assessment environment'
            : 'Preparing security assessment environment'
        }
      });

      // Start container with progressive status updates based on deployment mode
      if (deploymentMode === 'local-cli') {
        this.emit('event', {
          type: 'output',
          content: '▶ Initializing Python assessment environment...',
          timestamp: Date.now()
        });
      } else {
        this.emit('event', {
          type: 'output',
          content: '▶ Initializing security assessment container...',
          timestamp: Date.now()
        });
      }
      
      await this.activeContainer.start();
      
      // Initial startup messages based on deployment mode
      this.scheduleTimer(() => {
        if (deploymentMode === 'local-cli') {
          this.emit('event', {
            type: 'output',
            content: '◆ Python environment ready',
            timestamp: Date.now()
          });
        } else {
          this.emit('event', {
            type: 'output',
            content: '◆ Container started successfully',
            timestamp: Date.now()
          });
        }
      }, 500);

      this.scheduleTimer(() => {
        if (deploymentMode === 'local-cli') {
          this.emit('event', {
            type: 'output', 
            content: '◆ Setting up direct Python security assessment environment',
            timestamp: Date.now()
          });
        } else if (deploymentMode === 'single-container') {
          this.emit('event', {
            type: 'output', 
            content: '◆ Setting up minimal containerized security environment',
            timestamp: Date.now()
          });
        } else {
          this.emit('event', {
            type: 'output', 
            content: '◆ Setting up isolated security sandbox environment',
            timestamp: Date.now()
          });
        }
      }, 1000);


      // Provider is already emitted in preflight checks (✓ Provider: ... at ~900ms).
      // Avoid emitting here to prevent interleaving with tool discovery output.

      this.scheduleTimer(() => {
        if (deploymentMode === 'local-cli') {
          this.emit('event', {
            type: 'output',
            content: '◆ Loading Python-based cybersecurity tools...',
            timestamp: Date.now()
          });
        } else {
          this.emit('event', {
            type: 'output',
            content: '◆ Discovering cybersecurity assessment tools...',
            timestamp: Date.now()
          });
        }
      }, 1800);

      // (startup thinking emitted earlier to avoid gaps)
      
      this.emit('started');

      // Wait for container to finish
      this.activeContainer.wait((err, data) => {
        if (err) {
          // Emit container errors as events instead of console.error
          this.emit('event', {
            type: 'output',
            content: `Container wait error: ${err}`,
            timestamp: Date.now()
          });
        } else if (data && data.StatusCode !== 0) {
          // Emit container exit errors as events instead of console.error
          this.emit('event', {
            type: 'output',
            content: `Container exited with error code: ${data.StatusCode}`,
            timestamp: Date.now()
          });
        } else {
          // Container completed successfully - ensure cleanup
          this.isExecutionActive = false;
          this.streamEventBuffer = '';
          this.discardingTruncatedEvent = false;
        }
      });
    } catch (error) {
      this.isExecutionActive = false;
      this.abortController = undefined;
      this.streamEventBuffer = '';
      this.emit('error', error);
      throw error;
    }
  }

  /**
   * Parse structured events from stdout and capture tool discovery
   */
  private parseEvents(data: string) {
    processCyberEventStreamChunk(data, this.getEventStreamParserState(), {
      emitEvent: event => this.emit('event', event),
      handleEvent: eventData => this.handleParsedDockerEvent(eventData),
      onParseError: error => {
        this.emit('event', {
          type: 'output',
          content: `Error parsing event: ${error}`,
          timestamp: Date.now()
        });
      },
      sanitizeInput: input => input.replace(/[\x00-\x08\x0B\x0C\x0E-\x1A\x1C-\x1F\x7F-\x9F\uFFFD]/g, ''),
      onAfterParsedEvent: () => this.handleInteractivePrompts(),
      onAfterChunk: () => this.handleInteractivePrompts()
    });
  }

  private getEventStreamParserState(): CyberEventStreamParserState {
    const service = this;
    return {
      get streamEventBuffer() { return service.streamEventBuffer; },
      set streamEventBuffer(value: string) { service.streamEventBuffer = value; },
      get discardingTruncatedEvent() { return service.discardingTruncatedEvent; },
      set discardingTruncatedEvent(value: boolean | undefined) { service.discardingTruncatedEvent = value ?? false; },
      get inToolExecution() { return service.inToolExecution; },
      set inToolExecution(value: boolean) { service.inToolExecution = value; },
      get toolOutputBuffer() { return service.toolOutputBuffer; },
      set toolOutputBuffer(value: string) { service.toolOutputBuffer = value; },
      get sawBackendToolOutput() { return service.sawBackendToolOutput; },
      set sawBackendToolOutput(value: boolean) { service.sawBackendToolOutput = value; },
      get lastToolHadBackendOutput() { return service.lastToolHadBackendOutput; },
      set lastToolHadBackendOutput(value: boolean | undefined) {
        service.lastToolHadBackendOutput = value === true;
      },
      get currentToolName() { return service._currentToolName; },
      set currentToolName(value: string | undefined) { service._currentToolName = value; }
    };
  }

  private handleParsedDockerEvent(eventData: any): void {
    emitStatusEvents(eventData, {
      emitEvent: event => this.emitParsedEvent(event),
      onComplete: () => {
        this.seenOperationComplete = true;
        this.emit('complete');
      },
      onUserHandoff: () => this.handleUserHandoffAutoConfirm()
    });
  }

  private handleUserHandoffAutoConfirm(): void {
    if (!this.autoConfirm) {
      return;
    }

    logger.info('Auto-confirming user_handoff');
    this.scheduleTimer(() => {
      if (this.containerStream && this.isExecutionActive) {
        try {
          this.containerStream.write('\r\n');
          logger.info('stdin write (auto-confirm)', { data: '\r\\n' });
          this.scheduleTimer(() => {
            try { if (this.containerStream && this.isExecutionActive) this.containerStream.write('\r\n'); } catch {}
          }, 200);
          this.scheduleTimer(() => {
            try { if (this.containerStream && this.isExecutionActive) this.containerStream.write('execute\r\n'); } catch {}
          }, 1200);
        } catch (err) {
          logger.error('stdin write (auto-confirm) error', err as any);
        }
      }
    }, 200);
  }

  /**
   * Handle interactive prompts by automatically sending appropriate responses
   */
  private handleInteractivePrompts() {
    // Don't process prompts if container is not actively running
    // This prevents UI from showing stale prompts after assessment completion
    if (!this.isExecutionActive || !this.containerStream) {
      return;
    }

    // Check for assessment execution prompt and auto-execute (original behavior)
    // The prompt may have a module prefix like "◆ web > " or similar
    // Support multiple variants of the execute prompt (with or without quotes/box UI wording)
    const executePromptPattern = /Press\s+Enter\s+or\s+type\s+["']?execute["']?\s+to\s+start\s+assessment|Type\s+["']?execute["']?\s*\(default\)|^\s*execute\s*:\s*press\s+enter/ims;

    if (executePromptPattern.test(this.streamEventBuffer)) {
      logger.info('Prompt detected: auto-sending Enter', { bufferLength: this.streamEventBuffer.length });
      // Give a brief delay to ensure the container is ready for input
      this.scheduleTimer(() => {
        if (this.containerStream && this.isExecutionActive) {
          try {
            // Send execute command directly for exec sessions
            this.containerStream.write('execute\r\n');
            logger.info('stdin write sent', { data: 'execute\\r\\n' });
            this.autoExecuteSent = true;
            // Safety resend Enter after 500ms in case first is missed
            this.scheduleTimer(() => {
              try {
                if (this.containerStream && this.isExecutionActive) {
                  this.containerStream.write('\r\n');
                  logger.info('stdin fallback sent', { data: '\\r\\n' });
                }
              } catch {}
            }, 500);
          } catch (err) {
            logger.error('stdin write error', err as any);
          }
        }
      }, 500); // Increased initial delay for exec sessions

      // Remove the prompt from buffer to prevent duplicate executions (tolerant to quotes/spacing)
      this.streamEventBuffer = this.streamEventBuffer
        .replace(/.*Press\s+Enter\s+or\s+type\s+["']?execute["']?\s+to\s+start\s+assessment[^\n]*\n?/gi, '')
        .replace(/.*Type\s+["']?execute["']?\s*\(default\)[^\n]*\n?/gi, '');
    }
  }

  /**
   * Stop the running assessment - forcefully kills container and job
   */
  async stop(): Promise<void> {
    if (!this.isExecutionActive) {
      return;
    }

    try {
      this.clearPendingTimers();
      if (this.activeExec) {
        await this.stopActiveExecProcess();
        this.activeExec = undefined;
        this.activeExecRunId = undefined;
      } else if (this.activeContainer && this.activeContainerOwner) {
        // Force kill the ad-hoc container to ensure immediate termination
        await this.activeContainer.kill('SIGKILL');
        this.activeContainer = undefined;
        this.activeContainerOwner = false;
      }

      this.releaseContainerStream(true);

      this.isExecutionActive = false;
      this.abortController = undefined;
      this.emit('stopped');
      // Don't log here - let the App component handle user-facing messages
    } catch {
      // Force cleanup even if termination fails
      this.releaseContainerStream(true);
      this.activeExec = undefined;
      this.activeExecRunId = undefined;
      this.activeContainer = undefined;
      this.activeContainerOwner = false;
      this.isExecutionActive = false;
      this.abortController = undefined;
      this.emit('stopped');
    }
  }

  /**
   * Send user input to the container
   */
  async sendUserInput(input: string): Promise<void> {
    if (!this.containerStream || !this.isExecutionActive) {
      throw new Error('No active container to send input to');
    }

    try {
      // Send input to container stdin with newline
      const payload = input + '\n';
      logger.info('stdin write (user)', { data: payload });
      this.containerStream.write(payload);
    } catch (error) {
      logger.error('stdin write (user) error', error as any);
      // Re-throw error for caller to handle, don't use console.error
      throw new Error(`Error sending input to container: ${error}`);
    }
  }

  /**
   * Check if assessment is running
   */
  isAssessing(): boolean {
    return this.isExecutionActive;
  }

  /**
   * Check if Docker is available
   */
  static async checkDocker(): Promise<boolean> {
    try {
      const dockerClient = new Dockerode(getDockerConnectionOptions());
      await dockerClient.ping();
      return true;
    } catch {
      return false;
    }
  }

  /**
   * Stop the active container
   */
  async stopContainer(): Promise<void> {
    if (!this.activeContainer || !this.activeContainerOwner) {
      return;
    }
    
    try {
      await this.activeContainer.stop();
      this.activeContainer = undefined;
      this.activeContainerOwner = false;
    } catch (error) {
      // Container might already be stopped
      this.activeContainer = undefined;
      this.activeContainerOwner = false;
    }
  }

  /**
   * Stop a docker exec session running inside a persistent service container.
   *
   * Dockerode does not expose an Exec.kill API. Writing Ctrl-C to the hijacked
   * stream is only advisory and can be ignored by the Python process or a child
   * tool, so follow it with an explicit kill command inside the container.
   */
  private async stopActiveExecProcess(): Promise<void> {
    const exec = this.activeExec as any;
    const container = this.activeContainer as any;

    try {
      this.containerStream?.write?.('\x03'); // SIGINT for cooperative shutdown
    } catch {}

    if (!container || !exec) {
      return;
    }

    const execRunId = this.activeExecRunId;
    if (!execRunId) {
      logger.warn('Cannot force-stop docker exec process without run id');
      return;
    }

    const quotedRunId = `'${execRunId.replace(/'/g, `'\\''`)}'`;
    const killScript = [
      `run_id=${quotedRunId}`,
      'marker="CYBER_EXEC_RUN_ID=$run_id"',
      'pids=""',
      'for env_file in /proc/[0-9]*/environ; do',
      '  pid="${env_file#/proc/}"',
      '  pid="${pid%/environ}"',
      '  [ "$pid" = "1" ] && continue',
      '  if tr "\\000" "\\n" < "$env_file" 2>/dev/null | grep -Fx "$marker" >/dev/null 2>&1; then',
      '    pids="$pids $pid"',
      '  fi',
      'done',
      '[ -z "$pids" ] && exit 0',
      'all="$pids"',
      'parents="$pids"',
      'while [ -n "$parents" ]; do',
      '  next=""',
      '  for parent in $parents; do',
      '    for stat_file in /proc/[0-9]*/stat; do',
      '      child="${stat_file#/proc/}"',
      '      child="${child%/stat}"',
      '      [ "$child" = "1" ] && continue',
      '      ppid="$(awk \'{print $4}\' "$stat_file" 2>/dev/null || true)"',
      '      if [ "$ppid" = "$parent" ]; then',
      '        case " $all " in',
      '          *" $child "*) ;;',
      '          *) next="$next $child"; all="$all $child" ;;',
      '        esac',
      '      fi',
      '    done',
      '  done',
      '  parents="$next"',
      'done',
      'kill -TERM $all 2>/dev/null || true',
      'sleep 0.5',
      'kill -KILL $all 2>/dev/null || true',
    ].join('\n');

    try {
      const killer = await container.exec({
        Cmd: ['/bin/sh', '-lc', killScript],
        AttachStdout: true,
        AttachStderr: true,
        Tty: false,
        WorkingDir: '/app'
      });

      await new Promise<void>((resolve, reject) => {
        killer.start({}, (err: Error | null | undefined, stream: any) => {
          if (err) {
            reject(err);
            return;
          }
          if (!stream || typeof stream.on !== 'function') {
            resolve();
            return;
          }
          let settled = false;
          let timeout: NodeJS.Timeout;
          const finish = () => {
            if (settled) return;
            settled = true;
            clearTimeout(timeout);
            resolve();
          };
          const fail = (error: Error) => {
            if (settled) return;
            settled = true;
            clearTimeout(timeout);
            reject(error);
          };
          stream.on('end', finish);
          stream.on('close', finish);
          stream.on('error', fail);
          // Some Docker mocks/streams do not emit lifecycle events.
          timeout = setTimeout(finish, 1000);
        });
      });
    } catch (error) {
      logger.warn('Failed to force-stop docker exec process', error as any);
    }
  }

  private getProjectRootCandidates(): string[] {
    const candidates: string[] = [];
    if (process.env.CYBER_PROJECT_ROOT) {
      candidates.push(process.env.CYBER_PROJECT_ROOT);
    }

    let cursor = process.cwd();
    for (let depth = 0; depth < 8; depth += 1) {
      candidates.push(cursor);
      const parent = path.dirname(cursor);
      if (parent === cursor) break;
      cursor = parent;
    }

    return uniquePaths(candidates);
  }

  private buildAdHocContainerBinds(outputPath: string): string[] {
    const binds: string[] = [];

    if (isExistingDirectory(outputPath)) {
      binds.push(`${outputPath}:/app/outputs`);
    }

    const addProjectBind = (hostDirName: string, containerPath: string) => {
      for (const root of this.getProjectRootCandidates()) {
        const hostPath = path.join(root, hostDirName);
        if (isExistingDirectory(hostPath)) {
          binds.push(`${hostPath}:${containerPath}:delegated`);
          return;
        }
      }
    };

    addProjectBind('tools', '/app/tools');
    addProjectBind('external_plugins', '/app/external_plugins');

    const home = process.env.HOME || process.env.USERPROFILE;
    if (home) {
      const homePlugins = path.join(home, '.cyber-autoagent', 'modules');
      if (isExistingDirectory(homePlugins)) {
        binds.push(`${homePlugins}:/app/home_plugins:delegated`);
      }
    }

    return binds;
  }

  /**
   * Reset lightweight per-run flags and buffers
   */
  private resetSessionState(): void {
    this.clearPendingTimers();
    this.releaseContainerStream(false);
    this.autoExecuteSent = false;
    this.seenOperationComplete = false;
    this.streamEventBuffer = '';
    this.discardingTruncatedEvent = false;
    this.activeExecRunId = undefined;
  }

  /**
   * Cleanup resources and remove all event listeners
   */
  cleanup(): void {
    this.clearPendingTimers();
    // Stop any active container
    if (this.activeContainer && this.activeContainerOwner) {
      this.stopContainer().catch(error => {
        // Silently handle cleanup errors - not critical for user experience
      });
    }
    
    this.releaseContainerStream(true);
    
    // Abort any pending operations
    this.abortController?.abort();
    
    // Remove all event listeners to prevent memory leaks
    this.removeAllListeners();
    
    // Reset state
    this.isExecutionActive = false;
    this.activeContainer = undefined;
    this.activeContainerOwner = false;
    this.activeExec = undefined;
    this.activeExecRunId = undefined;
    this.abortController = undefined;
    
    // DirectDockerService cleaned up - emit event instead of console.log
    this.emit('event', {
      type: 'output',
      content: 'DirectDockerService cleaned up',
      timestamp: Date.now()
    });
  }

  /**
   * Find the running service container for reuse.
   * Prefers exact name match (container_name), then falls back to Compose labels.
   */
  private async findServiceContainer(): Promise<Dockerode.Container | null> {
    try {
      const containers = await this.dockerClient.listContainers({ all: true });
      // Prefer exact name match and running state
      let candidate = containers.find(c => c.State === 'running' && (c.Names || []).some(n => n.replace(/^\//, '') === 'cyber-autoagent'));
      if (!candidate) {
        // Fallback: match by compose service label
        candidate = containers.find(c => c.State === 'running' && c.Labels && (c.Labels as any)['com.docker.compose.service'] === 'cyber-autoagent');
      }
      if (!candidate) return null;
      const cont = this.dockerClient.getContainer(candidate.Id);
      try {
        const info = await cont.inspect();
        logger.info('Service container candidate', {
          name: (candidate.Names || [])[0],
          image: candidate.Image,
          tty: info?.Config?.Tty,
          openStdin: info?.Config?.OpenStdin,
        });
      } catch {}
      return cont;
    } catch {
      return null;
    }
  }

  /**
   * Infer the compose network by inspecting a known stack container and returning its first network name.
   */
  private async inferComposeNetworkFrom(containerName: string): Promise<string | null> {
    try {
      const containers = await this.dockerClient.listContainers({ all: true });
      const target = containers.find(c => (c.Names || []).some(n => n.replace(/^\//, '') === containerName));
      if (!target) return null;
      const info = await this.dockerClient.getContainer(target.Id).inspect();
      const networks = info.NetworkSettings?.Networks || {} as Record<string, unknown>;
      const names = Object.keys(networks);
      return names.length > 0 ? names[0] : null;
    } catch {
      return null;
    }
  }

  /**
   * Exec into an existing container and stream events, mirroring createContainer path.
   */
  private async execIntoContainer(
    container: Dockerode.Container,
    args: string[],
    env: string[],
    deploymentMode: DeploymentMode
  ): Promise<void> {
    // Reset per-run state at the beginning of a new exec session
    this.resetSessionState();
    this.abortController = new AbortController();
    // Fallback auto-execute in exec reuse path
    this.isExecutionActive = true;
    this.activeContainer = container;
    this.activeContainerOwner = false;
    const execRunId = `cyber-exec-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    this.activeExecRunId = execRunId;
    
    // Prepare command (python entrypoint + args) to align with container Entrypoint
    const cmd = ['python', '/app/src/cyberautoagent.py', ...args];

    // Ensure TTY and stdin are enabled for interactive prompts
    const exec = await container.exec({
      Cmd: cmd,
      AttachStdout: true,
      AttachStderr: true,
      AttachStdin: true,
      Tty: true,
      Env: [...env, `CYBER_EXEC_RUN_ID=${execRunId}`],
      WorkingDir: '/app'
    });

    this.activeExec = exec;

    const stream: any = await new Promise((resolve, reject) => {
      exec.start({ hijack: true, stdin: true }, (err, s) => {
        if (err) return reject(err);
        resolve(s);
      });
    });

    this.containerStream = stream;
    // Reset completion flag for new exec session (already done in resetSessionState, keep for safety)
    this.seenOperationComplete = false;
    // Clear any residual buffer so prompt detection is fresh
    this.streamEventBuffer = '';
    this.discardingTruncatedEvent = false;

    // Don't send initial input - let the auto-response handler deal with prompts

    // Log exec start
    const cmdStr = ['python', '/app/src/cyberautoagent.py', ...args].join(' ');
    logger.info('Exec session started', { cmd: cmdStr });

    // Create event parser and pipe (TTY=true means single stream)
    const eventParser = new Transform({
      transform: (chunk, _enc, cb) => { this.parseEvents(chunk.toString()); cb(); }
    });
    this.eventParser = eventParser;
    stream.pipe(eventParser);

    eventParser.on('error', (error) => {
      logger.error('Event parser error', error as any);
      this.emit('event', { type: 'output', content: `Event parser error: ${error}`, timestamp: Date.now() });
    });
    stream.on('error', (error: any) => {
      logger.error('Exec stream error', error);
      this.emit('event', { type: 'output', content: `Stream error: ${error}`, timestamp: Date.now() });
    });
    stream.on('end', () => {
      this.isExecutionActive = false;
      this.abortController = undefined;
      this.clearPendingTimers();
      this.activeExec = undefined;
      this.activeExecRunId = undefined;
      this.streamEventBuffer = '';
      this.discardingTruncatedEvent = false;
      this.releaseContainerStream(false);
      this.activeContainer = undefined;
      this.activeContainerOwner = false;
      logger.info('Exec stream ended', { seenOperationComplete: this.seenOperationComplete });
      if (this.seenOperationComplete) this.emit('complete');
      else this.emit('stopped');
    });

    // Startup user messages to mirror container path
    this.emit('event', {
      type: 'output',
      content: deploymentMode === 'local-cli' ? '▶ Initializing Python assessment environment...' : '▶ Initializing security assessment (exec)...',
      timestamp: Date.now()
    });

    this.scheduleTimer(() => {
      this.emit('event', { type: 'output', content: '◆ Container ready (exec)', timestamp: Date.now() });
    }, 500);

    // Handle abort
    this.abortController?.signal.addEventListener('abort', () => {
      this.stop();
    });

    // Consume the stream to trigger transform events
    eventParser.on('data', () => {});

    this.emit('started');
  }
  
  /**
   * Dispose of the service (alias for cleanup)
   */
  dispose(): void {
    this.cleanup();
  }

  /**
   * Ensure required Docker resources exist
   */
  static async ensureDockerResources(): Promise<void> {
    const dockerClient = new Dockerode(getDockerConnectionOptions());

    // Check if network exists
    try {
      await dockerClient.getNetwork('cyberagent-network').inspect();
    } catch {
      // Create network if it doesn't exist
      await dockerClient.createNetwork({
        Name: 'cyberagent-network',
        Driver: 'bridge',
      });
    }

    // Check if image exists
    try {
      await dockerClient.getImage('cyber-autoagent:sudo').inspect();
    } catch {
      throw new Error('Docker image cyber-autoagent:sudo not found. Please run setup first.');
    }
  }
}
