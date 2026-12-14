const issueTypes=[
  '1. 停止工作','2. 质量问题','3. 缺少配件','4. 物流问题',
  '5. 货不对板','6. 买家原因','独立站退回','其它',
];
const rules=[
  ['5. 货不对板',/货不对板|错发|发错|错货|收到错误(?:商品|型号)|型号不符/],
  ['3. 缺少配件',/缺少.{0,12}配件|配件.{0,12}(?:缺失|遗漏)|缺件|缺少(?:接线器|地插|螺丝|遥控器)/],
  ['4. 物流问题',/物流|未送达|包裹丢失|运输损坏|延迟配送/],
  ['6. 买家原因',/买家原因|不想要|买错|误购|不合适|改变主意|非故障退货/],
  ['1. 停止工作',/停止工作|不工作|无输出|不亮|无电压|无法通电|无法开机|全部失效|不通电|无法点亮/],
  ['2. 质量问题',/质量|闪烁|进水|生锈|破损|断裂|损坏|变色|故障|失灵|耐用性|防水性|品控|坏需保修/],
];
function issueCategory(description) {
  const text=String(description||'').trim();
  if(issueTypes.includes(text))return text;
  return rules.find(([,pattern])=>pattern.test(text))?.[0]||null;
}
module.exports={issueTypes,issueCategory};
