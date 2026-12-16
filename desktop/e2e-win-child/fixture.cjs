// Offline SSE formats from tests/test_live_custom_provider.py. Only a
// storyteller request can obtain the fresh marker expected on screen.
const assert = require('node:assert/strict')
function events(responses, model, text) {
  if (responses) {
    const item = {id:'msg_fixture',type:'message',role:'assistant',status:'completed',
      content:[{type:'output_text',text,annotations:[]}]}
    const result = {id:'resp_fixture',object:'response',status:'completed',model,output:[item],
      usage:{input_tokens:4,output_tokens:3,total_tokens:7}}
    return [{type:'response.created',response:{...result,status:'in_progress',output:[]}},
      {type:'response.output_text.delta',delta:text,output_index:0,content_index:0,item_id:item.id},
      {type:'response.completed',response:result}]
  }
  const chunk={id:'chatcmpl-fixture',object:'chat.completion.chunk',model}
  return [{...chunk,choices:[{index:0,delta:{role:'assistant'},finish_reason:null}]},
    {...chunk,choices:[{index:0,delta:{content:text},finish_reason:'stop'}],
    usage:{prompt_tokens:4,completion_tokens:3,total_tokens:7}}]
}
function fixture(responseMode, url, site, body, delivery, marker) {
  assert.equal(url,responseMode?'/v1/responses':'/v1/chat/completions')
  assert.equal(body.stream,true)
  assert.ok(body.model)
  const messages=responseMode?body.input:body.messages
  assert(Array.isArray(messages))
  const story=responseMode?site==='T067':messages.some(m=>m.role==='system' && String(m.content).replace(/\r/g,'').trim()===delivery)
  const reply=story?{narration:marker,actions:[]}:
    site==='T065'?{valid:true,reason:'Fixture',category:'none'}:{text:'A quiet afternoon.'}
  const stream=events(responseMode,body.model,JSON.stringify(reply))
    .map(e=>'data: '+JSON.stringify(e)+'\n\n').join('')+(responseMode?'':'data: [DONE]\n\n')
  return {story,stream}
}
module.exports={fixture}
