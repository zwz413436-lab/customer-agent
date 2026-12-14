const express = require('express');
const {translationLanguages}=require('../server/translation-fallback');

function createSandbox(client, apiKey) {
  const app = express();
  app.use(express.json({ limit: '256kb' }));
  app.post('/api/translate', async (req, res) => {
    const text = req.body?.text;
    if (typeof text !== 'string' || !text.trim()) {
      return res.status(400).json({ error: '缺少文本' });
    }
    const languages=translationLanguages(req.body);
    if(!languages)return res.status(400).json({error:'不支持的翻译方向'});
    try {
      const parts = text.split(/(\r\n|\n|\r)/);
      const lines = parts.map((line, index) => ({ line, index }))
        .filter(({ line, index }) => index % 2 === 0 && line.trim());
      const last = lines.at(-1);
      if (last.line.trim() === 'SUNVIE Support Team' && lines.at(-2)?.line.trim() === 'Bob') {
        lines.splice(-2);
      } else if (last.line.trim() === 'Bob') {
        lines.pop();
      }
      for (let offset = 0; offset < lines.length; offset += 100) {
        const batch = lines.slice(offset, offset + 100);
        const response = await client.translate({
          key: apiKey,
          requestBody: { q: batch.map(({ line }) => line), format: 'text', ...languages }
        }, { timeout: 10000, retry: false });
        const translations = response.data?.data?.translations;
        if (!Array.isArray(translations) || translations.length !== batch.length ||
            translations.some(item => typeof item?.translatedText !== 'string' || !item.translatedText.trim())) {
          return res.status(502).json({ error: '翻译服务未返回完整译文' });
        }
        batch.forEach(({ index }, i) => {
          parts[index] = translations[i].translatedText.trim().replace(/\s*[\r\n]+\s*/g, ' ');
        });
      }
      return res.json({ translated: parts.join(''), original: text });
    } catch (error) {
      const status = Number(error.response?.status);
      const upstream = error.response?.data?.error;
      const reason = Array.isArray(upstream?.details)
        ? upstream.details.find(detail => detail?.['@type'] === 'type.googleapis.com/google.rpc.ErrorInfo')?.reason
        : undefined;
      const allowedReasons = new Set(['API_KEY_INVALID', 'API_KEY_SERVICE_BLOCKED', 'API_KEY_IP_ADDRESS_BLOCKED',
        'API_KEY_HTTP_REFERRER_BLOCKED', 'SERVICE_DISABLED', 'BILLING_DISABLED']);
      const code = allowedReasons.has(reason) ? reason
        : upstream?.status === 'INVALID_ARGUMENT' ? 'INVALID_ARGUMENT' : 'reason_unavailable';
      console.error('Cloud Translation v2 request failed:', Number.isInteger(status) ? status : 'transport_error', code);
      return res.status(502).json({ error: '翻译服务不可用' });
    }
  });
  return app;
}

function startTranslationService(apiKey, port = 3106) {
  const { google } = require('googleapis');
  const client = google.translate('v2').translations;
  return createSandbox(client, apiKey).listen(port, '127.0.0.1');
}

if (require.main === module) {
  const apiKey = process.env.GOOGLE_TRANSLATE_API_KEY?.trim();
  if (!apiKey) {
    console.error('请设置 GOOGLE_TRANSLATE_API_KEY');
    process.exitCode = 1;
  } else {
    const server = startTranslationService(apiKey);
    server.on('listening', () => {
      console.log('Translation v2 sandbox listening on http://127.0.0.1:3106');
    });
    server.on('error', error => {
      console.error('Translation v2 startup failed:', error.code);
      process.exitCode = 1;
    });
  }
}

module.exports = { createSandbox, startTranslationService };
