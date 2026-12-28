/**
 * Cyber-AutoAgent Configuration Context - Settings Management
 * 
 * Provides centralized configuration management for all application settings including
 * AI model providers, Docker execution parameters, memory scope, observability,
 * and security assessment preferences. Supports persistent configuration storage
 * with automatic environment variable integration.
 * 
 * Key Features:
 * - Multi-provider AI model support (AWS Bedrock, Ollama, LiteLLM)
 * - Persistent configuration storage in user home directory
 * - Automatic environment variable integration for sensitive credentials
 * - Comprehensive validation and default value management
 * - Type safety with TypeScript interfaces
 * 
 * Configuration Structure:
 * - Model Provider Settings: AI models, regions, authentication
 * - Docker Execution: Container settings, volumes, timeouts
 * - Assessment Parameters: duration/token/cost budgets, confirmations, output formats
 * - Memory Management: Qdrant service settings, query scope, and retention
 * - Observability: Langfuse integration, evaluation metrics
 * - UI Preferences: themes, display options, debugging
 * 
 * Configuration management for all application settings
 */

import React, { createContext, useContext, useState, useCallback, useMemo, useRef, useEffect, FC, ReactNode } from 'react';
import * as fs from 'fs/promises';
import * as path from 'path';
import * as os from 'os';
import { loggingService } from '../services/LoggingService.js';
import { getDeploymentDefaults } from '../config/deployment.js';
import { DeploymentDetector } from '../services/DeploymentDetector.js';
import { RawEnvironmentMap } from '../utils/env.js';

export type EnvironmentMap = RawEnvironmentMap;


/**
 * Main Configuration Interface - Complete Settings Schema
 * 
 * Defines the complete configuration structure for Cyber-AutoAgent with
 * comprehensive type safety and detailed documentation for each setting.
 * All sensitive credentials support environment variable integration.
 */
export interface Config {
  // AI Model Provider Configuration
  /** Primary AI model provider (AWS Bedrock, Ollama local, Gemini or LiteLLM proxy) */
  modelProvider: 'bedrock' | 'ollama' | 'litellm' | 'gemini';
  /** Main assessment model identifier (e.g., 'claude-sonnet-4', 'llama3.1:8b') */
  modelId: string;
  /** Vector embedding model for semantic memory and evaluation */
  embeddingModel?: string;
  llmApiBase?: string;
  llmApiKey?: string;
  embeddingProvider?: string;
  embeddingApiBase?: string;
  embeddingApiKey?: string;
  embeddingDimensions?: number | null;

  /** Quality evaluation model for assessment validation */
  evaluationModel?: string;
  /** Swarm tool coordination model */
  swarmModel?: string;
  /** AWS region for Bedrock API calls */
  awsRegion: string;
  /** AWS Bearer token for Bedrock authentication (optional) */
  awsBearerToken?: string;
  /** AWS Access Key ID for programmatic access */
  awsAccessKeyId?: string;
  /** AWS Secret Access Key for programmatic access */
  awsSecretAccessKey?: string;
  /** AWS Session Token for temporary credentials */
  awsSessionToken?: string;
  /** AWS profile name for credential resolution */
  awsProfile?: string;
  /** AWS role ARN to assume before invoking providers */
  awsRoleArn?: string;
  /** Session name when assuming AWS roles */
  awsSessionName?: string;
  /** Web identity token file path for IRSA / OIDC flows */
  awsWebIdentityTokenFile?: string;
  /** Custom AWS STS endpoint for private or GovCloud regions */
  awsStsEndpoint?: string;
  /** External ID for cross-account role assumptions */
  awsExternalId?: string;
  /** Optional override for SageMaker runtime base URL */
  sagemakerBaseUrl?: string;
  /** Ollama server host URL for local model serving */
  ollamaHost?: string;
  /** Ollama server context length */
  ollamaContextLength?: number;
  /** Ollama server timeout */
  ollamaTimeout?: number;
  /** Ollama keep-alive for models */
  ollamaKeepAlive?: string;

  // Model Pricing Configuration (per 1K tokens)
  /** Custom model pricing configuration - overrides defaults */
  modelPricing?: {
    [modelId: string]: {
      inputCostPer1k: number;
      outputCostPer1k: number;
      /** Cost per 1k cache read tokens (prompt caching - ~25% of input cost) */
      cacheReadCostPer1k?: number;
      /** Cost per 1k cache write tokens (prompt caching - ~125% of input cost) */
      cacheWriteCostPer1k?: number;
      description?: string;
    };
  };

  // LiteLLM API Integration - Third-party model provider credentials
  /** OpenAI API key for GPT models via LiteLLM */
  openaiApiKey?: string;
  /** Anthropic API key for Claude models via LiteLLM */
  anthropicApiKey?: string;
  /** Google Gemini API key for Gemini models via LiteLLM */
  geminiApiKey?: string;
  /** X.AI API key for Grok models via LiteLLM */
  xaiApiKey?: string;
  /** Cohere API key for Command models via LiteLLM */
  cohereApiKey?: string;
  /** Azure OpenAI API key */
  azureApiKey?: string;
  /** Azure OpenAI API base URL */
  azureApiBase?: string;
  /** Azure OpenAI API version */
  azureApiVersion?: string;
  /** Reasoning effort for O-series/GPT-5 models (low/medium/high) */
  reasoningEffort?: 'low' | 'medium' | 'high';
  /** Reasoning text verbosity for Azure Responses API models (low/medium/high, default: medium) */
  reasoningVerbosity?: 'low' | 'medium' | 'high';
  /** Max completion tokens for reasoning models (overrides max_tokens) */
  maxCompletionTokens?: number;
  /** Sampling temperature for the primary model */
  temperature?: number;
  /** nucleus sampling parameter for providers that support it */
  topP?: number;
  /** Max output tokens for standard/thinking models */
  maxTokens?: number;
  /** Thinking budget for Claude thinking models */
  thinkingBudget?: number;
  /** Bedrock effort level for Claude Opus 4.5/Sonnet 4.5/Haiku 4.5 (low/medium/high) */
  bedrockEffort?: 'low' | 'medium' | 'high';
  /** Enable tool search beta feature for Claude Opus 4.5+ (dynamic tool discovery) */
  enableToolSearch?: boolean;
  /** Enable tool examples beta feature for Claude Opus 4.5+ (enhanced tool definitions) */
  enableToolExamples?: boolean;
  /** Limit model requests to tokens per minute. */
  rateLimitTokensPerMinute?: number;
  /** Limit model requests to requests per minute. */
  rateLimitRequestsPerMinute?: number;
  /** Limit model concurrent requests. */
  rateLimitConcurrency?: number;

  // Docker Container Execution Configuration
  /** Docker image name for assessment execution */
  dockerImage: string;
  /** Container execution timeout in seconds */
  dockerTimeout: number;
  /** Additional volume mounts for container access */
  volumes?: string[];

  // Security Assessment Execution Parameters
  /** Required duration budget in minutes before automatic termination */
  budgetMaxDuration: number;
  /** Optional total token budget before automatic termination */
  budgetMaxTokens?: number;
  /** Optional total cost budget before automatic termination */
  budgetMaxCost?: number;
  /** Automatically approve tool executions without user confirmation */
  autoApprove: boolean;
  /** Enable interactive tool confirmation prompts (inverse of autoApprove) */
  confirmations: boolean;
  /** Maximum concurrent assessment threads */
  maxThreads: number;
  /** Output report format preference */
  outputFormat: 'markdown' | 'json' | 'html';
  /** Enable detailed debug logging and verbose output */
  verbose: boolean;
  /** HTTP headers to mark authorized bug bounty traffic */
  bugBountyHeaders?: Record<string, string>;
  /** Optional proxy URL shared by HTTP and HTTPS assessment traffic */
  httpProxy?: string;
  /** JSON credentials imported into the credential store when the next assessment begins. */
  assessmentCredentialsJson?: string;

  // Context Management
  /** Conversation window size - max messages in history */
  conversationWindow?: number;
  /** Preserve first N messages (system prompts) */
  conversationPreserveFirst?: number;
  /** Preserve last N messages (recent context) */
  conversationPreserveLast?: number;
  /** Tool max result size before truncation (chars) */
  toolMaxResultChars?: number;
  /** Tool artifact threshold - externalize outputs larger than this (chars) */
  toolArtifactThreshold?: number;

  // Execution Configuration  
  /** Preferred execution mode for assessments */
  executionMode?: 'python-cli' | 'docker-single' | 'docker-stack';
  /** Allow fallback to other execution modes if preferred is unavailable */
  allowExecutionFallback: boolean;

  // Memory Settings
  memoryMode: 'shared' | 'operation'; // Qdrant query scope
  /** Next-task direction passed to Python as --work-selection; unset lets the Python default/env apply */
  workSelection?: 'auto' | 'coverage' | 'impact';
  /** CTF mode passed to Python as --ctf; unset lets the Python default/env apply */
  ctfMode?: boolean;
  /** Flag format regex passed to Python as --flag-format */
  flagFormat?: string;
  /** Exact flag length passed to Python as --flag-length */
  flagLength?: number;
  keepMemory: boolean; // Keep memory data after operation completes
  qdrantUrl?: string; // Optional Qdrant service URL; local filesystem storage is the default
  qdrantApiKey?: string;

  // Output Settings
  outputDir: string; // Base directory for output artifacts

  // UI Settings
  theme: 'default' | 'dark' | 'light' | 'hacker' | 'retro';
  showMemoryUsage: boolean;
  showOperationId: boolean; // Show operation ID in UI

  // Environment Variables
  environment: EnvironmentMap;

  // Report Settings
  reportSettings: {
    includeRemediation: boolean;
    includeCWE: boolean;
    includeTimestamps: boolean;
    includeEvidence: boolean;
    includeMemoryOps: boolean;
  };

  // Observability Settings
  observability: boolean; // Enable observability with Langfuse
  langfuseHost?: string;
  langfuseHostOverride?: boolean; // Force use of langfuseHost even in Docker
  langfusePublicKey?: string;
  langfuseSecretKey?: string;
  langfuseEncryptionKey?: string;
  langfuseSalt?: string;
  enableLangfusePrompts?: boolean; // Enable Langfuse prompt management
  langfusePromptLabel?: string; // Prompt label (production, staging, dev)
  langfusePromptCacheTTL?: number; // Cache TTL in seconds

  // Phoenix Observability Settings
  phoenixObservability?: boolean; // Enable Phoenix trace export (opt-in, disabled by default)
  phoenixHost?: string; // Phoenix base URL used by the app
  phoenixProjectName?: string; // Project name stamped onto traces (openinference.project.name)
  phoenixApiKey?: string; // Optional API key for authenticated Phoenix deployments

  // Evaluation Settings
  autoEvaluation: boolean; // Enable automatic evaluation after operations
  evaluationBatchSize?: number; // Number of items per evaluation batch
  minToolAccuracyScore?: number;
  minEvidenceQualityScore?: number;
  minAnswerRelevancyScore?: number;
  minContextPrecisionScore?: number;
  // LLM-driven evaluation configuration
  minToolCalls?: number;
  minEvidence?: number;
  evalMaxWaitSecs?: number;
  evalPollIntervalSecs?: number;
  evalSummaryMaxChars?: number;

  // Setup Status
  isConfigured: boolean;
  hasSeenWelcome?: boolean; // Track if user has seen welcome tutorial
  deploymentMode?: 'local-cli' | 'single-container' | 'full-stack'; // Selected deployment mode

  // Backward compatibility
  enableObservability?: boolean; // Deprecated, use observability instead
  updateChannel?: string; // Update channel for future use

  // Model Context Protocol servers
  mcp: MCPConfig;
}

/**
 * MCP Configuration
 *
 * Defines the configuration schema for Model Context Protocol (MCP) connections.
 * Supports multiple transports (stdio, sse, streamable_http) with per-connection
 * execution and plugin settings.
 */
export interface MCPConfig {
  /** Whether MCP integration is enabled globally */
  enabled: boolean;

  /** List of configured MCP connections */
  connections: MCPConnection[];
}

/**
 * MCP Connection Configuration
 *
 * Describes a single MCP connection, including its transport type, startup
 * command or remote endpoint, and operational limits.
 */
export interface MCPConnection {
  /** Unique identifier for the MCP connection */
  id: string;

  /** Transport protocol for communication */
  transport: 'stdio' | 'sse' | 'streamable-http';

  /**
   * Command to start the MCP server (for stdio-based transports).
   * Example: ["python", "-m", "mymcp.server"]
   */
  command?: string[];

  /**
   * URL of the MCP server (for HTTP-based transports such as streamable_http).
   * Example: "https://htb-mcp.example.com/mcp"
   */
  server_url?: string;

  /**
   * Optional HTTP headers to send with requests (for HTTP-based transports).
   * Supports environment variable substitution via ${VAR_NAME}.
   */
  headers?: Record<string, string>;

  /** List of plugins to enable (use ["*"] for all plugins) */
  plugins: string[];

  /** Maximum allowed execution time for MCP tools (in seconds) */
  timeoutSeconds?: number;

  /** List of allowed tools (use ["*"] for all tools) */
  allowedTools: string[];
}

/**
 * Configuration Context Interface - Provider Methods
 * 
 * Defines the complete API for configuration management including
 * CRUD operations, persistence, and validation.
 */
interface ConfigContextType {
  /** Current configuration state with all settings */
  config: Config;
  /** Whether the config is still loading from disk */
  isConfigLoading: boolean;
  /** Update configuration with partial changes (supports deep merge) */
  updateConfig: (updates: Partial<Config>) => void;
  /** Persist current configuration to user's home directory */
  saveConfig: () => Promise<void>;
  /** Load configuration from persistent storage */
  loadConfig: () => Promise<void>;
  /** Load configuration and re-run validation */
  validateAndLoadConfig: () => Promise<void>;
  /** Reset all settings to application defaults */
  resetToDefaults: () => void;
}

// Get deployment-aware defaults for observability settings
const deploymentDefaults = getDeploymentDefaults();

export const defaultConfig: Config = {
  // Model Provider Settings
  modelProvider: (process.env.CYBER_AGENT_PROVIDER || 'bedrock') as Config['modelProvider'],
  modelId: process.env.CYBER_AGENT_LLM_MODEL || 'global.anthropic.claude-opus-4-5-20251101-v1:0',
  embeddingModel: process.env.CYBER_AGENT_EMBEDDING_MODEL || 'amazon.titan-embed-text-v2:0',
  llmApiBase: process.env.CYBER_AGENT_LLM_API_BASE,
  llmApiKey: process.env.CYBER_AGENT_LLM_API_KEY,
  embeddingProvider: process.env.CYBER_AGENT_EMBEDDING_PROVIDER,
  embeddingApiBase: process.env.CYBER_AGENT_EMBEDDING_API_BASE,
  embeddingApiKey: process.env.CYBER_AGENT_EMBEDDING_API_KEY,
  embeddingDimensions: Number(process.env.CYBER_AGENT_EMBEDDING_DIMENSIONS) || undefined,

  evaluationModel: process.env.CYBER_AGENT_EVALUATION_MODEL || process.env.CYBER_AGENT_LLM_MODEL || 'us.anthropic.claude-sonnet-4-5-20250929-v1:0',
  swarmModel: process.env.CYBER_AGENT_SWARM_MODEL || process.env.CYBER_AGENT_LLM_MODEL || 'us.anthropic.claude-sonnet-4-5-20250929-v1:0',
  temperature: 0.5,
  awsRegion: process.env.AWS_REGION || 'us-east-1',
  awsBearerToken: process.env.AWS_BEARER_TOKEN_BEDROCK,
  awsAccessKeyId: process.env.AWS_ACCESS_KEY_ID,
  awsSecretAccessKey: process.env.AWS_SECRET_ACCESS_KEY,
  awsSessionToken: process.env.AWS_SESSION_TOKEN,
  awsProfile: process.env.AWS_PROFILE || process.env.AWS_DEFAULT_PROFILE,
  awsRoleArn: process.env.AWS_ROLE_ARN || process.env.AWS_ROLE_NAME,
  awsSessionName: process.env.AWS_ROLE_SESSION_NAME,
  awsWebIdentityTokenFile: process.env.AWS_WEB_IDENTITY_TOKEN_FILE,
  awsStsEndpoint: process.env.AWS_STS_ENDPOINT,
  awsExternalId: process.env.AWS_EXTERNAL_ID,
  sagemakerBaseUrl: process.env.SAGEMAKER_BASE_URL,
  ollamaHost: process.env.OLLAMA_HOST || 'http://localhost:11434',
  ollamaContextLength: parseInt(process.env.OLLAMA_CONTEXT_LENGTH) || null,
  ollamaTimeout: parseFloat(process.env.OLLAMA_TIMEOUT) || 120,
  ollamaKeepAlive: process.env.OLLAMA_KEEP_ALIVE || null,

  // Model Pricing (per 1K tokens)
  modelPricing: {
  },

  // LiteLLM API Keys
  openaiApiKey: process.env.OPENAI_API_KEY,
  anthropicApiKey: process.env.ANTHROPIC_API_KEY,
  geminiApiKey: process.env.GEMINI_API_KEY,
  xaiApiKey: process.env.XAI_API_KEY,
  cohereApiKey: process.env.COHERE_API_KEY,
  azureApiKey: process.env.AZURE_API_KEY,
  azureApiBase: process.env.AZURE_API_BASE,
  azureApiVersion: process.env.AZURE_API_VERSION,

  // Docker Settings
  dockerImage: 'cyber-autoagent:latest',
  dockerTimeout: 300,
  volumes: [],

  // Assessment Settings
  budgetMaxDuration: 60,
  budgetMaxTokens: undefined,
  budgetMaxCost: undefined,
  autoApprove: true, // Default to auto-approve (bypass confirmations)
  confirmations: false, // Default to disabled confirmations
  maxThreads: 10,
  outputFormat: 'markdown',
  verbose: false, // Default to non-verbose mode
  bugBountyHeaders: {},
  httpProxy: '',
  assessmentCredentialsJson: process.env.CYBER_ASSESSMENT_CREDENTIALS,

  // Context Management
  conversationWindow: 100, // Default conversation window size (sliding window)
  conversationPreserveFirst: 1, // Preserve system messages
  conversationPreserveLast: 5, // Preserve recent context (reduced from 12 to prevent pruning deadlock)
  toolMaxResultChars: undefined, // Max tool output before truncation, auto based on context size
  toolArtifactThreshold: undefined, // Externalize outputs larger than this, auto based on context size

  // Execution Configuration
  executionMode: undefined, // Auto-select based on availability
  allowExecutionFallback: true, // Allow fallback modes by default

  // Memory Settings
  memoryMode: 'operation', // Restrict retrieval to this operation by default
  keepMemory: true, // Keep memory data after operation (default from Python CLI)
  qdrantUrl: process.env.QDRANT_URL,
  qdrantApiKey: process.env.QDRANT_API_KEY,

  // Output Settings
  outputDir: './outputs', // Default base directory for output artifacts

  // UI Settings
  theme: 'retro', // Default to retro theme for 80s aesthetic
  showMemoryUsage: false,
  showOperationId: true, // Show operation ID for tracking

  // Environment Variables
  environment: {} as EnvironmentMap,

  // Report Settings
  reportSettings: {
    includeRemediation: true,
    includeCWE: true,
    includeTimestamps: true,
    includeEvidence: true, // Include evidence in reports
    includeMemoryOps: true // Include memory operations in reports
  },

  // Observability Settings - deployment-aware defaults
  observability: deploymentDefaults.observabilityDefault || false, // Smart defaults based on deployment mode
  langfuseHost: process.env.LANGFUSE_HOST || deploymentDefaults.langfuseHost || 'http://localhost:3000',
  langfuseHostOverride: false, // Let container auto-detect by default
  langfusePublicKey: process.env.LANGFUSE_PUBLIC_KEY || 'cyber-public',
  langfuseSecretKey: process.env.LANGFUSE_SECRET_KEY || 'cyber-secret',
  langfuseEncryptionKey: process.env.LANGFUSE_ENCRYPTION_KEY,
  langfuseSalt: process.env.LANGFUSE_SALT,
  enableLangfusePrompts: deploymentDefaults.observabilityDefault || false,
  langfusePromptLabel: 'production',
  langfusePromptCacheTTL: 300,

  // Phoenix observability settings - opt-in, disabled by default everywhere
  phoenixObservability: false,
  phoenixHost: process.env.PHOENIX_HOST || deploymentDefaults.phoenixHost || '',
  phoenixProjectName: process.env.PHOENIX_PROJECT_NAME || 'cyber-autoagent',
  phoenixApiKey: process.env.PHOENIX_API_KEY,

  // Evaluation Settings - deployment-aware defaults  
  autoEvaluation: deploymentDefaults.evaluationDefault || false, // Smart defaults based on deployment mode
  evaluationBatchSize: 5,
  minToolAccuracyScore: 0.8,
  minEvidenceQualityScore: 0.7,
  minAnswerRelevancyScore: 0.7,
  minContextPrecisionScore: 0.8,
  // LLM-driven evaluation configuration (UI defaults)
  minToolCalls: 3,
  minEvidence: 1,
  evalMaxWaitSecs: 30,
  evalPollIntervalSecs: 5,
  evalSummaryMaxChars: 8000,

  // Model rate limits
  rateLimitTokensPerMinute: undefined,
  rateLimitRequestsPerMinute: undefined,
  rateLimitConcurrency: undefined,

  // Setup Status
  isConfigured: false,
  deploymentMode: 'local-cli', // Default to Local CLI for minimal setup

  // MCP
  mcp: {
    enabled: false,
    connections: [],
  }
};

export const ConfigContext = createContext<ConfigContextType | undefined>(undefined);

const normalizeMemoryConfig = (loaded: any): any => {
  const normalized = { ...loaded };
  if (normalized.memoryMode === 'auto') normalized.memoryMode = 'shared';
  if (normalized.memoryMode === 'fresh') normalized.memoryMode = 'operation';
  if (normalized.memoryMode !== 'shared' && normalized.memoryMode !== 'operation') {
    normalized.memoryMode = 'operation';
  }
  delete normalized.memoryPath;
  delete normalized.memoryBackend;
  delete normalized.opensearchHost;
  delete normalized.opensearchUsername;
  delete normalized.opensearchPassword;
  delete normalized.memoryModel;
  return normalized;
};

/**
 * ConfigProvider - Enterprise Configuration Management Provider
 * 
 * Wraps the application with centralized configuration management including
 * persistence, validation, and deployment-aware defaults.
 * 
 * Automatically loads configuration on mount and provides methods for
 * real-time updates with immediate persistence.
 */
export const ConfigProvider: FC<{ children: ReactNode }> = ({ children }) => {
  const [config, setConfig] = useState<Config>(defaultConfig);
  const [isConfigLoading, setIsConfigLoading] = useState(true);
  const configFilePath = useMemo(() => {
    const configDir = process.env.CYBER_CONFIG_DIR || path.join(os.homedir(), '.cyber-autoagent');
    return path.join(configDir, 'config.json');
  }, []);

  // Use a ref to get the latest config in callbacks without adding a dependency
  const configRef = useRef(config);
  useEffect(() => {
    configRef.current = config;
  }, [config]);

  const deepMerge = (target: any, source: any) => {
    const output = { ...target };
    if (target && typeof target === 'object' && source && typeof source === 'object') {
      Object.keys(source).forEach(key => {
        const value = (source as any)[key];
        // Skip undefined so defaults are preserved
        if (value === undefined) {
          return;
        }
        if (value && typeof value === 'object' && !Array.isArray(value) && key in target) {
          (output as any)[key] = deepMerge((target as any)[key], value);
        } else {
          (output as any)[key] = value;
        }
      });
    }
    return output;
  };

  const updateConfig = useCallback((updates: Partial<Config>) => {
    setConfig(prevConfig => {
      const next = deepMerge(prevConfig, updates);
      // Keep ref in sync immediately so saveConfig sees latest values
      configRef.current = next;
      return next;
    });
  }, []);

  // Persist confirmations/autoApprove changes immediately to survive app restarts
  useEffect(() => {
    (async () => {
      try {
        // Only persist when confirmations or autoApprove change to avoid excessive writes
        // Compare with ref to avoid writing on initial load
        const prev = configRef.current;
        if (prev.confirmations !== config.confirmations || prev.autoApprove !== config.autoApprove) {
          await fs.mkdir(path.dirname(configFilePath), { recursive: true });
          await fs.writeFile(configFilePath, JSON.stringify(config, null, 2));
          loggingService.info('Persisted confirmations/autoApprove to:', configFilePath);
        }
      } catch (e) {
        loggingService.warn?.('Non-fatal: failed to persist confirmations/autoApprove', e);
      }
    })();
  }, [config.confirmations, config.autoApprove, configFilePath]);

  const saveConfig = useCallback(async () => {
    try {
      await fs.mkdir(path.dirname(configFilePath), { recursive: true });
      // Always save the most up-to-date config from ref to avoid stale writes
      await fs.writeFile(configFilePath, JSON.stringify(configRef.current, null, 2));
      loggingService.info('Config saved successfully to:', configFilePath);
    } catch (error) {
      loggingService.error('Failed to save config:', error);
      throw error; // Re-throw so ConfigEditor can show error message
    }
  }, [configFilePath]);

  const loadConfig = useCallback(async () => {
    setIsConfigLoading(true);
    try {
      const data = await fs.readFile(configFilePath, 'utf-8');
      const loadedConfig = normalizeMemoryConfig(JSON.parse(data));

      // Preserve saved confirmations/autoApprove exactly as-is
      if (loadedConfig.confirmations !== undefined) {
        // no-op, will be merged below
      }
      if (loadedConfig.autoApprove !== undefined) {
        // no-op, will be merged below
      }

      // Apply deployment-aware defaults for observability and evaluation
      const deploymentMode = loadedConfig.deploymentMode || 'local-cli';
      if ((deploymentMode === 'local-cli' || deploymentMode === 'single-container')) {
        // Default to disabled for local/single-container modes unless explicitly set
        if (loadedConfig.observability === undefined) {
          loadedConfig.observability = false;
        }
        if (loadedConfig.autoEvaluation === undefined) {
          loadedConfig.autoEvaluation = false;
        }
      }

      // For sensitive fields like passwords/tokens, respect the saved value
      // even if it's empty. Don't let env vars override explicitly saved empty values.
      // Only use env vars as defaults when the field is undefined (not saved).
      if (loadedConfig.awsBearerToken === '') {
        // User explicitly saved an empty bearer token, keep it empty
        loadedConfig.awsBearerToken = '';
      }
      if (loadedConfig.awsAccessKeyId === '') {
        loadedConfig.awsAccessKeyId = '';
      }
      if (loadedConfig.awsSecretAccessKey === '') {
        loadedConfig.awsSecretAccessKey = '';
      }

      setConfig(prev => deepMerge(prev, loadedConfig));
    } catch (error) {
      // If the file doesn't exist or is invalid, we just use the default config
    } finally {
      setIsConfigLoading(false);
    }
  }, [configFilePath]);

  const validateAndLoadConfig = useCallback(async () => {
    setIsConfigLoading(true);
    let loadedConfig: Partial<Config> = {};
    try {
      const data = await fs.readFile(configFilePath, 'utf-8');
      loadedConfig = normalizeMemoryConfig(JSON.parse(data));
    } catch (error) {
      // File not found or invalid, proceed with defaults
    }

    const detector = DeploymentDetector.getInstance();
    detector.clearCache(); // Always get fresh data on startup
    const liveDeployments = await detector.detectDeployments(loadedConfig as Config);
    const configuredMode = loadedConfig.deploymentMode;

    if (configuredMode) {
      const isModeHealthy = liveDeployments.availableDeployments.find(
        d => d.mode === configuredMode && d.isHealthy
      );

      if (!isModeHealthy) {
        // Preserve user selection but mark as needing attention so UI can guide them
        loadedConfig.isConfigured = loadedConfig.isConfigured ?? false;
      }
    }

    // Apply deployment-aware defaults for observability and evaluation
    const deploymentMode = loadedConfig.deploymentMode || 'local-cli';
    if ((deploymentMode === 'local-cli' || deploymentMode === 'single-container')) {
      // Default to disabled for local/single-container modes unless explicitly set
      if (loadedConfig.observability === undefined) {
        loadedConfig.observability = false;
      }
      if (loadedConfig.autoEvaluation === undefined) {
        loadedConfig.autoEvaluation = false;
      }
    }

    setConfig(prev => deepMerge(prev, loadedConfig));
    setIsConfigLoading(false);
  }, [configFilePath]);

  const resetToDefaults = useCallback(() => {
    setConfig(defaultConfig);
  }, []);

  // Load and validate configuration on component mount
  useEffect(() => {
    validateAndLoadConfig();
  }, [validateAndLoadConfig]);

  const contextValue = useMemo(() => ({
    config,
    isConfigLoading,
    updateConfig,
    saveConfig,
    loadConfig,
    validateAndLoadConfig,
    resetToDefaults,
  }), [config, isConfigLoading, updateConfig, saveConfig, loadConfig, validateAndLoadConfig, resetToDefaults]);

  return (
    <ConfigContext.Provider value={contextValue}>
      {children}
    </ConfigContext.Provider>
  );
};

const fallbackContext: ConfigContextType = {
  config: defaultConfig,
  isConfigLoading: false,
  updateConfig: () => { },
  saveConfig: async () => { },
  loadConfig: async () => { },
  validateAndLoadConfig: async () => { },
  resetToDefaults: () => { },
};

/**
 * useConfig Hook - Configuration Access and Management
 * 
 * Custom React hook for accessing configuration state and methods.
 * Must be used within a ConfigProvider component tree.
 * 
 * @returns {ConfigContextType} Complete configuration API
 * @throws {Error} When used outside of ConfigProvider
 * 
 * @example
 * ```tsx
 * const { config, updateConfig, saveConfig } = useConfig();
 * 
 * // Update model provider
 * updateConfig({ modelProvider: 'ollama' });
 * 
 * // Persist changes
 * await saveConfig();
 * ```
 */
export const useOptionalConfig = () => useContext(ConfigContext) ?? fallbackContext;

export const useConfig = (): ConfigContextType => {
  const configurationContext = useOptionalConfig();
  if (!configurationContext) {
    throw new Error('useConfig hook must be used within a ConfigProvider component. Ensure your component is wrapped with <ConfigProvider>.');
  }
  return configurationContext;
};
