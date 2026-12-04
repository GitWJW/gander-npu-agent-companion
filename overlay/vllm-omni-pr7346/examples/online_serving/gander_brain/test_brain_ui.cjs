const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const context=vm.createContext({URL});
const profiles=path.resolve(__dirname,'../realtime_web/app/static/profiles');
for(const file of ['common.js','minicpm_native.js'])vm.runInContext(fs.readFileSync(path.join(profiles,file),'utf8'),context);
vm.runInContext(fs.readFileSync(__dirname+'/brain.js','utf8'),context);
const profile=context.OmniRealtimeProfiles['minicpm-native']();
for(const type of ['brain.speech_started','brain.speech_confirmed','brain.asr_started','brain.turn_final','input_audio_buffer.speech_started'])
  assert.equal(profile.mapEvent({type,turn_id:'user',text:'hello'}).kind,'ignore');
assert.equal(profile.mapEvent({type:'output_audio_buffer.cleared',response_id:'old'}).kind,'interrupt');
assert.equal(profile.mapEvent({type:'output_audio_buffer.cleared',response_id:'old'}).responseId,'old');
assert.equal(profile.mapEvent({type:'response.output_audio.delta',response_id:'old',delta:'AAAA'}).kind,'audio');
assert.equal(profile.mapEvent({type:'response.output_audio.delta',response_id:'new',delta:'AAAA'}).kind,'audio');
assert.equal(profile.mapEvent({type:'response.listen'}).kind,'listen');
console.log('Gander model-controlled interruption mapping passed');

const direct = vm.createContext({ URL, OMNI_REALTIME_CONFIG: { profile: 'gander-native' } });
for (const file of ['common.js', 'minicpm_native.js']) {
  vm.runInContext(fs.readFileSync(path.join(profiles, file), 'utf8'), direct);
}
vm.runInContext(fs.readFileSync(path.join(__dirname, 'brain.js'), 'utf8'), direct);
const conversation = direct.OmniRealtimeProfiles['gander-native']();
assert.equal(conversation.camera, false);
assert.equal(profile.camera, false);
assert.equal(conversation.screenShare, false);
assert.equal(profile.screenShare, false);
assert.equal(conversation.initialMessages({}, '')[0].type, 'session.update');
console.log('Audio-only Gander console keeps native session setup');
