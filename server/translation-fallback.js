function translationLanguages(input = {}) {
  const source=input.source ?? 'en',target=input.target ?? 'zh-CN';
  return (source==='en'&&target==='zh-CN') || (source==='zh-CN'&&target==='en') ? {source,target} : null;
}

async function translateWithFallback(text, request = fetch, options = {}) {
  const languages=translationLanguages(options);
  if(!languages)throw new Error('unsupported_translation_direction');
  try {
    const response = await request('http://127.0.0.1:3106/api/translate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, ...languages }),
      signal: AbortSignal.timeout(20000)
    });
    if (response.ok) {
      const { translated } = await response.json();
      if (typeof translated === 'string' && translated.trim()) return translated;
    }
  } catch {
    // A local v2 outage should still allow the legacy provider to respond.
  }
  return translateLegacy(text, request,languages);
}

async function translateLegacy(text, request = fetch, options = {}) {
  const languages=translationLanguages(options);
  if(!languages)throw new Error('unsupported_translation_direction');
  const parts = text.split(/(\r\n|\n|\r)/);
  const indices = parts.flatMap((line, i) => i % 2 === 0 && line.trim() ? [i] : []);
  if (parts[indices.at(-1)]?.trim() === 'SUNVIE Support Team' &&
      parts[indices.at(-2)]?.trim() === 'Bob') indices.splice(-2);
  else if (parts[indices.at(-1)]?.trim() === 'Bob') indices.pop();
  const signal = AbortSignal.timeout(10000);
  for (const index of indices) {
    const url = 'https://translate.googleapis.com/translate_a/single?client=gtx&sl='+languages.source+'&tl='+languages.target+'&dt=t&q=' +
      encodeURIComponent(parts[index]);
    const response = await request(url, { signal });
    if (!response.ok) throw new Error('legacy_translation_failed');
    const [segments] = await response.json();
    const translated = segments?.map(segment => segment[0]).join('').trim();
    if (!translated) throw new Error('legacy_translation_empty');
    parts[index] = translated.replace(/\s*[\r\n]+\s*/g, ' ');
  }
  return parts.join('');
}

module.exports = { translateWithFallback, translateLegacy, translationLanguages };
