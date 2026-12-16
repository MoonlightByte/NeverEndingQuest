const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const {execFileSync} = require('node:child_process')
const {root, install} = require('./collect.cjs')
const name = 'Mira Willowmere'
const sheet = path.join(root, 'characters', 'mira_willowmere.json')
const adventure = 'The_Thornwood_Watch'
function seed() {
  assert(!fs.existsSync(root), 'Will not seed over existing player data')
  const load = file => JSON.parse(fs.readFileSync(path.join(process.cwd(),'modules',adventure,file),'utf8'))
  const area = load('areas/TW001_BU.json')
  const place = area.locations.find(x => x.locationId === 'TW06')
  const tracker = load('party_tracker_BU.json')
  Object.assign(tracker, {module: adventure, partyMembers:[name], partyNPCs:[]})
  Object.assign(tracker.worldConditions, {
    year:1492, month:'Springmonth', day:1, time:'12:09:00', season:'Spring', dayNightCycle:'Day',
    activeEncounter:'', activeCombatEncounter:'', currentLocation:place.name, currentLocationId:place.locationId,
    currentArea:area.areaName, currentAreaId:area.areaId
  })
  // Same new_live_state operation as core/nql/occupants.py, reduced to the one occupied place.
  const loc = JSON.stringify('loc:'+adventure+'/'+place.locationId)
  const world = [
    'rules { transfer unequips; wear any; }',
    'clock "second" at 43320658140;',
    'location '+loc+' named '+JSON.stringify(place.name)+';',
    'character "char:roster-conversion" named "Roster conversion" at '+loc+' { }',
    'character "char:mira-willowmere" named "'+name+'" at '+loc+' { }',
    'map { party "char:mira-willowmere"; visited '+loc+'; }',''
  ].join('\n')
  const engine = path.join(install,'resources/server/_internal/bin/firelight-apply.exe')
  const request = doc => {
    const input = path.join(__dirname,'child-seed-input.json')
    fs.writeFileSync(input,JSON.stringify({world,...doc}),{flag:'wx'})
    const fd = fs.openSync(input,'r')
    let res
    try {
      res = JSON.parse(execFileSync(engine, [], {encoding:'utf8',timeout:20000,stdio:[fd,'pipe','pipe']}))
    } finally {
      fs.closeSync(fd)
      fs.unlinkSync(input)
    }
    assert(res.ok && res.live_state, 'Seed refused by engine: '+JSON.stringify(res.diagnostics || res.error))
    return res.live_state
  }
  const state = request({new_live_state:true})
  assert.deepEqual(request({live_state:state, locations:[JSON.parse(loc)]}), state)
  const character = {
    name, character_role:'player', character_type:'player', type:'player', status:'alive',
    level:1, class:'Wizard', race:'Elf', background:'Sage', alignment:'neutral good',
    experience_points:100, exp_required_for_next_level:300, hitPoints:8, maxHitPoints:8,
    armorClass:12, initiative:2, proficiencyBonus:2, speed:30, condition:'none',
    abilities:{strength:8,dexterity:14,constitution:14,intelligence:17,wisdom:12,charisma:10},
    savingThrows:['Intelligence','Wisdom'], skills:['Arcana','History'], equipment:[],
    temporaryEffects:[], injuries:[], classFeatures:[], racialTraits:[], languages:['Common','Elvish']
  }
  fs.mkdirSync(path.dirname(sheet),{recursive:true})
  for (const [file,value] of [[sheet,character],[path.join(root,'party_tracker.json'),tracker],
    [path.join(root,'live_state.json'),state]]) fs.writeFileSync(file,JSON.stringify(value,null,2),{flag:'wx'})
}
module.exports = {name,sheet,seed}
