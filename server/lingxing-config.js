const fs = require('fs');
const path = require('path');

function readCredentials(env = process.env, envPath = path.join(__dirname, '..', '.env'), purpose = 'default') {
  if (!['default','return','refund'].includes(purpose)) throw new Error('lingxing_credential_purpose_invalid');
  const values = {};
  if (fs.existsSync(envPath)) {
    for (const line of fs.readFileSync(envPath, 'utf8').split(/\r?\n/)) {
      const match = line.match(/^\s*(LINGXING_(?:(?:RETURN|REFUND)_)?APP_(?:ID|SECRET))\s*=\s*(.*?)\s*$/);
      if (!match) continue;
      let value = match[2];
      if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) value = value.slice(1, -1);
      values[match[1]] = value;
    }
  }
  const prefix = purpose === 'default' ? 'LINGXING_' : 'LINGXING_'+purpose.toUpperCase()+'_';
  const idKey=prefix+'APP_ID',secretKey=prefix+'APP_SECRET';
  if (purpose !== 'default') {
    const selected=env[idKey] !== undefined || env[secretKey] !== undefined ? env : values;
    if (!selected[idKey] || !selected[secretKey]) throw new Error('lingxing_'+purpose+'_credentials_incomplete');
    return {appId:selected[idKey],appSecret:selected[secretKey]};
  }
  return {appId:env[idKey] ?? values[idKey] ?? '',appSecret:env[secretKey] ?? values[secretKey] ?? ''};
}
module.exports = { readCredentials };
