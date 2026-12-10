import {afterAll, expect, it} from '@jest/globals';

const values = {
  CYBER_AGENT_PROVIDER: 'litellm',
  CYBER_AGENT_LLM_MODEL: 'openai/local-chat',
  CYBER_AGENT_LLM_API_BASE: 'http://127.0.0.1:10100/inference/v1',
  CYBER_AGENT_LLM_API_KEY: 'chat-fixture',
  CYBER_AGENT_EMBEDDING_PROVIDER: 'litellm',
  CYBER_AGENT_EMBEDDING_MODEL: 'ollama/mxbai-embed-large:latest',
  CYBER_AGENT_EMBEDDING_API_BASE: 'http://127.0.0.1:11434',
  CYBER_AGENT_EMBEDDING_API_KEY: 'embedding-fixture',
  CYBER_AGENT_EMBEDDING_DIMENSIONS: '1024',
};
const previous = Object.fromEntries(Object.keys(values).map(key => [key, process.env[key]]));
Object.assign(process.env, values);
afterAll(() => {
  for (const [key, value] of Object.entries(previous)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
});

it('loads mixed-provider environment defaults for interactive and headless startup', async () => {
  const {defaultConfig} = await import('../../../src/contexts/ConfigContext.js');
  expect(defaultConfig).toEqual(expect.objectContaining({
    modelProvider: 'litellm',
    modelId: 'openai/local-chat',
    evaluationModel: 'openai/local-chat',
    swarmModel: 'openai/local-chat',
    llmApiBase: values.CYBER_AGENT_LLM_API_BASE,
    llmApiKey: 'chat-fixture',
    embeddingProvider: 'litellm',
    embeddingModel: 'ollama/mxbai-embed-large:latest',
    embeddingApiBase: values.CYBER_AGENT_EMBEDDING_API_BASE,
    embeddingApiKey: 'embedding-fixture',
    embeddingDimensions: 1024,
  }));
});
