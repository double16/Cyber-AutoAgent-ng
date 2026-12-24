import {EventEmitter} from 'events';
import {afterEach, beforeEach, describe, expect, it, jest} from '@jest/globals';

const existsSync = jest.fn(() => true);
const execFileSync = jest.fn(() => Buffer.from('Python 3.12.0'));
const spawn = jest.fn((_cmd: string, _args: string[], opts: any) => {
    const proc: any = new EventEmitter();
    proc.stdout = new EventEmitter();
    proc.stderr = new EventEmitter();
    proc.stdin = {write: jest.fn((_input: string, cb?: (err?: Error) => void) => cb?.())};
    proc.kill = jest.fn();
    proc.pid = 4321;
    proc.killed = false;
    proc.__opts = opts;
    setTimeout(() => proc.emit('exit', 0), 0);
    return proc;
});

jest.unstable_mockModule('fs', () => ({
    existsSync,
}));

jest.unstable_mockModule('child_process', () => ({
    exec: jest.fn(),
    spawn,
    execFileSync,
}));

const load = async () => import('../../../src/services/PythonExecutionService.js');

describe('PythonExecutionService broad environment construction', () => {
    beforeEach(() => {
        jest.useFakeTimers();
        jest.resetModules();
        existsSync.mockClear();
        execFileSync.mockClear();
        spawn.mockClear();
    });

    afterEach(() => {
        jest.useRealTimers();
    });

    it('passes CLI args and broad config-derived environment into the Python process', async () => {
        const {PythonExecutionService} = await load();
        const service = new PythonExecutionService();
        (service as any).preflightChecks = jest.fn(async () => true);
        const events: any[] = [];
        service.on('event', event => events.push(event));

        const promise = service.executeAssessment({
            module: 'api_scan',
            target: 'example.com',
            objective: 'audit api',
            continueOperation: true,
            resetFailed: true,
            resetPhases: '3,5-',
            reportOnly: 'report-1',
        } as any, {
            budgetMaxDuration: 60,
            modelProvider: 'litellm',
            modelId: 'gpt-test',
            awsRegion: 'us-west-1',
            confirmations: true,
            verbose: false,
            outputDir: 'outputs',
            environment: {extra_env: 'extra', http_proxy: 'http://older.example:8080'},
            httpProxy: 'http://127.0.0.1:8080',
            awsAccessKeyId: 'AKIA',
            awsSecretAccessKey: 'SECRET',
            awsSessionToken: 'SESSION',
            awsBearerToken: 'BEARER',
            awsProfile: 'profile',
            awsRoleArn: 'role',
            awsSessionName: 'session',
            awsWebIdentityTokenFile: '/tmp/token',
            awsStsEndpoint: 'https://sts.example',
            awsExternalId: 'external',
            sagemakerBaseUrl: 'https://sagemaker.example',
            ollamaHost: 'http://ollama',
            ollamaContextLength: 4096,
            ollamaTimeout: 30,
            ollamaKeepAlive: '10m',
            openaiApiKey: 'openai',
            anthropicApiKey: 'anthropic',
            geminiApiKey: 'gemini',
            xaiApiKey: 'xai',
            cohereApiKey: 'cohere',
            azureApiKey: 'azure',
            azureApiBase: 'https://azure.example',
            azureApiVersion: '2026-01-01',
            embeddingModel: 'embed',
            llmApiBase: 'http://127.0.0.1:10100/inference/v1',
            llmApiKey: 'chat-fixture',
            embeddingProvider: 'litellm',
            embeddingApiBase: 'http://127.0.0.1:11434',
            embeddingApiKey: 'embed-fixture',
            embeddingDimensions: 1024,
            maxTokens: 1000,
            temperature: 0,
            topP: 0.8,
            thinkingBudget: 500,
            reasoningEffort: 'medium',
            reasoningVerbosity: 'high',
            maxCompletionTokens: 1200,
            swarmModel: 'swarm',
            evaluationModel: 'judge',
            memoryModel: 'memory',
            rateLimitTokensPerMinute: 100,
            rateLimitRequestsPerMinute: 10,
            rateLimitConcurrency: 2,
            bugBountyHeaders: {X: 'Y'},
            conversationWindow: 20,
            conversationPreserveFirst: 1,
            conversationPreserveLast: 3,
            toolMaxResultChars: 400,
            toolArtifactThreshold: 800,
            observability: true,
            phoenixObservability: true,
            phoenixHost: 'http://phoenix.example:6006',
            phoenixProjectName: 'ops-project',
            phoenixApiKey: 'key-1',
            autoEvaluation: true,
            enableLangfusePrompts: true,
            langfuseHost: 'https://langfuse.example',
            langfusePublicKey: 'public',
            langfuseSecretKey: 'secret',
            langfusePromptLabel: 'staging',
            langfusePromptCacheTTL: 60,
            evaluationBatchSize: 7,
            minToolCalls: 4,
            minEvidence: 2,
            evalMaxWaitSecs: 90,
            evalPollIntervalSecs: 5,
            evalSummaryMaxChars: 9000,
            modelPricing: {
                'gpt-test': {
                    inputCostPer1k: 3,
                    outputCostPer1k: 9,
                    cacheReadCostPer1k: 1,
                    cacheWriteCostPer1k: 2,
                },
            },
        } as any);

        await actPromiseTick();
        await promise;

        expect(spawn).toHaveBeenCalledTimes(1);
        const [, args, opts] = spawn.mock.calls[0] as any;
        expect(args).toEqual(expect.arrayContaining([
            '--module', 'api_scan',
            '--target', 'example.com',
            '--continue',
            '--reset-failed',
            '--reset-phases', '3,5-',
            '--report', 'report-1',
            '--model', 'gpt-test',
            '--region', 'us-west-1',
        ]));
        expect(opts.detached).toBe(true);
        for (const key of ['http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY']) {
            expect(opts.env[key]).toBe('http://127.0.0.1:8080');
        }
        expect(opts.env.CYBER_OBJECTIVE).toBe('audit api');
        expect(opts.env.BYPASS_TOOL_CONSENT).toBe('false');
        expect(opts.env.AWS_ACCESS_KEY_ID).toBe('AKIA');
        expect(opts.env.AWS_BEARER_TOKEN_BEDROCK).toBe('BEARER');
        expect(opts.env.OLLAMA_CONTEXT_LENGTH).toBe('4096');
        expect(opts.env.OPENAI_API_KEY).toBe('openai');
        expect(opts.env.CYBER_AGENT_LLM_API_BASE).toBe('http://127.0.0.1:10100/inference/v1');
        expect(opts.env.CYBER_AGENT_LLM_API_KEY).toBe('chat-fixture');
        expect(opts.env.CYBER_AGENT_EMBEDDING_PROVIDER).toBe('litellm');
        expect(opts.env.CYBER_AGENT_EMBEDDING_API_BASE).toBe('http://127.0.0.1:11434');
        expect(opts.env.CYBER_AGENT_EMBEDDING_API_KEY).toBe('embed-fixture');
        expect(opts.env.CYBER_AGENT_EMBEDDING_DIMENSIONS).toBe('1024');
        expect(opts.env.AZURE_OPENAI_ENDPOINT).toBe('https://azure.example');
        expect(opts.env.CYBER_AGENT_SWARM_MODEL).toBe('swarm');
        expect(opts.env.CYBER_RATE_LIMIT_MAX_CONCURRENT).toBe('2');
        expect(opts.env.CYBER_BUG_BOUNTY_HEADERS).toBe(JSON.stringify({X: 'Y'}));
        expect(opts.env.CYBER_CONVERSATION_WINDOW).toBe('20');
        expect(opts.env.ENABLE_OBSERVABILITY).toBe('true');
        expect(opts.env.LANGFUSE_HOST).toBe('https://langfuse.example');
        expect(opts.env.ENABLE_PHOENIX).toBe('true');
        expect(opts.env.PHOENIX_HOST).toBe('http://phoenix.example:6006');
        expect(opts.env.PHOENIX_PROJECT_NAME).toBe('ops-project');
        expect(opts.env.PHOENIX_API_KEY).toBe('key-1');
        expect(opts.env.EVALUATION_BATCH_SIZE).toBe('7');
        expect(opts.env.EVAL_SUMMARY_MAX_CHARS).toBe('9000');
        expect(opts.env.CYBER_AGENT_PRICING_OUTPUT).toBe('0.009');
        expect(opts.env.EXTRA_ENV).toBe('extra');
        expect(events.some(event => event.type === 'operation_finalized')).toBe(true);
    });

    it('preserves inherited proxy variables when the field is blank', async () => {
        const names = ['http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY'] as const;
        const previous = Object.fromEntries(names.map(name => [name, process.env[name]]));
        try {
            for (const name of names) process.env[name] = `http://${name}.example:8080`;
            const {PythonExecutionService} = await load();
            const service = new PythonExecutionService();
            (service as any).preflightChecks = jest.fn(async () => true);
            const promise = service.executeAssessment(
                {module: 'web', target: 'example.com', objective: 'audit'} as any,
                {
                    budgetMaxDuration: 60,
                    modelProvider: 'litellm',
                    modelId: 'gpt-test',
                    awsRegion: 'us-east-1',
                    confirmations: false,
                    verbose: false,
                    outputDir: 'outputs',
                    environment: {},
                    httpProxy: '',
                } as any
            );
            await actPromiseTick();
            await promise;

            const opts = (spawn.mock.calls[0] as any)[2];
            for (const name of names) expect(opts.env[name]).toBe(`http://${name}.example:8080`);
        } finally {
            for (const name of names) {
                if (previous[name] === undefined) delete process.env[name];
                else process.env[name] = previous[name];
            }
        }
    });
});

async function actPromiseTick() {
    await Promise.resolve();
    jest.runOnlyPendingTimers();
    await Promise.resolve();
}
