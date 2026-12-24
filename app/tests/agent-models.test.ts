import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { createAgentModels } from '../src/lib/server/agent/models.ts';

describe('createAgentModels', () => {
  it('registers a configured OpenAI-compatible provider and selects its model', () => {
    const config = createAgentModels({
      MODEL_PROVIDER: 'openai-compatible',
      MODEL_ID: 'auto:zukr',
      MODEL_BASE_URL: 'http://127.0.0.1:3001/v1',
      MODEL_API_KEY: 'test-key'
    });

    assert.equal(config.modelProvider, 'openai-compatible');
    assert.equal(config.modelId, 'auto:zukr');
    assert.equal(
      config.models.getModel('openai-compatible', 'auto:zukr')?.baseUrl,
      'http://127.0.0.1:3001/v1'
    );
    assert.ok(config.models.getModel('openai', 'gpt-4o-mini'));
  });

  it('keeps the built-in provider selection when custom provider is not selected', () => {
    const config = createAgentModels({
      MODEL_PROVIDER: 'openai',
      MODEL_ID: 'gpt-4o-mini'
    });

    assert.equal(config.modelProvider, 'openai');
    assert.ok(config.models.getModel('openai', 'gpt-4o-mini'));
    assert.equal(config.models.getProvider('openai-compatible'), undefined);
  });

  it('rejects custom provider configuration without its base URL or model ID', () => {
    assert.throws(
      () => createAgentModels({ MODEL_PROVIDER: 'openai-compatible', MODEL_ID: 'auto:zukr' }),
      /MODEL_BASE_URL/
    );
    assert.throws(
      () => createAgentModels({
        MODEL_PROVIDER: 'openai-compatible',
        MODEL_BASE_URL: 'http://127.0.0.1:3001/v1'
      }),
      /MODEL_ID/
    );
    assert.throws(
      () => createAgentModels({
        MODEL_PROVIDER: 'openai-compatible',
        MODEL_ID: 'auto:zukr',
        MODEL_BASE_URL: 'ftp://127.0.0.1:3001/v1'
      }),
      /HTTP or HTTPS/
    );
  });

  it('sends an OpenAI-compatible request to the configured endpoint', async () => {
    let requestBody = '';
    let authorization: string | undefined;
    const server = createServer((request, response) => {
      authorization = request.headers.authorization;
      request.setEncoding('utf8');
      request.on('data', (chunk: string) => {
        requestBody += chunk;
      });
      request.on('end', () => {
        response.writeHead(200, { 'content-type': 'text/event-stream' });
        response.end([
          'data: {"id":"chatcmpl-test","object":"chat.completion.chunk","created":0,"model":"auto:zukr","choices":[{"index":0,"delta":{"content":"connected"},"finish_reason":null}]}',
          '',
          'data: {"id":"chatcmpl-test","object":"chat.completion.chunk","created":0,"model":"auto:zukr","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}',
          '',
          'data: [DONE]',
          '',
          ''
        ].join('\n'));
      });
    });

    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
    try {
      const address = server.address();
      assert.ok(address && typeof address !== 'string');
      const config = createAgentModels({
        MODEL_PROVIDER: 'openai-compatible',
        MODEL_ID: 'auto:zukr',
        MODEL_BASE_URL: `http://127.0.0.1:${address.port}/v1`,
        MODEL_API_KEY: 'test-key'
      });
      const model = config.models.getModel(config.modelProvider, config.modelId);
      assert.ok(model);

      const reply = await config.models.completeSimple(model, {
        messages: [{ role: 'user', content: 'ping', timestamp: 0 }]
      });

      assert.equal(authorization, 'Bearer test-key');
      assert.match(requestBody, /"model":"auto:zukr"/);
      assert.match(requestBody, /"content":"ping"/);
      assert.deepEqual(reply.content, [{ type: 'text', text: 'connected' }]);

      requestBody = '';
      const keylessConfig = createAgentModels({
        MODEL_PROVIDER: 'openai-compatible',
        MODEL_ID: 'auto:zukr',
        MODEL_BASE_URL: `http://127.0.0.1:${address.port}/v1`
      });
      const keylessModel = keylessConfig.models.getModel(keylessConfig.modelProvider, keylessConfig.modelId);
      assert.ok(keylessModel);
      await keylessConfig.models.completeSimple(keylessModel, {
        messages: [{ role: 'user', content: 'ping', timestamp: 0 }]
      });
      assert.equal(authorization, undefined, 'keyless requests do not send an Authorization header');
      assert.match(requestBody, /"model":"auto:zukr"/);
    } finally {
      await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
    }
  });
});
