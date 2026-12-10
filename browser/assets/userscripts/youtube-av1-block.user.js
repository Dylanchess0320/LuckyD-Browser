// ==UserScript==
// @name        YouTube AV1 Block (prefer VP9)
// @match       *://www.youtube.com/*
// @match       *://m.youtube.com/*
// @match       *://music.youtube.com/*
// @match       *://www.youtube-nocookie.com/*
// @run-at      document-start
// ==/UserScript==
//
// LuckyD built-in: hide AV1 support from YouTube so it serves VP9 instead.
//
// Why: many GPUs (e.g. AMD Vega/RSS integrated graphics) hardware-decode
// VP9 but have NO AV1 hardware decoder. Chromium still reports AV1 as
// "probably" playable (software dav1d), so YouTube serves AV1 — the most
// CPU-expensive decode of the lot, and the slowest to seek. Hiding AV1
// makes YouTube pick VP9, which those GPUs decode in hardware (or in
// software at a fraction of AV1's CPU). Same resolutions, same videos.
//
// The patch is synchronous (must beat the player's first codec probe at
// document-start), then self-reverts if the GPU turns out to accelerate
// AV1 in hardware (mediaCapabilities powerEfficient) — on such hardware
// AV1 is the better stream and stays. Disable this script in
// Extensions (userscripts) to opt out entirely.
(() => {
'use strict';
if(window.__ldAv1Block)return;window.__ldAv1Block=true;

const isAv1=(t)=>/av01|av1/i.test(String(t||''));
const mediaProto=window.HTMLMediaElement&&HTMLMediaElement.prototype;
const origCanPlay=mediaProto&&mediaProto.canPlayType;
try{
if(mediaProto&&origCanPlay){
mediaProto.canPlayType=function(t){if(isAv1(t))return'';return origCanPlay.apply(this,arguments);};
}
}catch(_){}
const mediaSource=window.MediaSource;
const origIsSupported=mediaSource&&mediaSource.isTypeSupported;
try{
if(mediaSource&&origIsSupported){
mediaSource.isTypeSupported=function(t){if(isAv1(t))return false;return origIsSupported.apply(this,arguments);};
}
}catch(_){}
const mc=navigator.mediaCapabilities;
const origDecodingInfo=mc&&mc.decodingInfo;
if(mc&&origDecodingInfo){
const bound=origDecodingInfo.bind(mc);
try{
mc.decodingInfo=function(cfg){
try{const c=cfg&&cfg.video&&cfg.video.contentType;if(isAv1(c))return Promise.resolve({supported:false,smooth:false,powerEfficient:false});}catch(_){}
return bound(cfg);};
}catch(_){/* non-writable on this build — canPlayType patch still applies */}
try{
bound({type:'file',video:{contentType:'video/webm; codecs="av01.0.08M.10"',width:1920,height:1080,bitrate:8000000,framerate:60,hardwareAcceleration:'prefer-hardware'},audio:{contentType:'audio/webm; codecs="opus"',channels:2,samplerate:48000}})
.then((info)=>{
if(info&&info.supported&&info.powerEfficient){
try{if(mediaProto&&origCanPlay)mediaProto.canPlayType=origCanPlay;}catch(_){}
try{if(mediaSource&&origIsSupported)mediaSource.isTypeSupported=origIsSupported;}catch(_){}
try{mc.decodingInfo=origDecodingInfo;}catch(_){}
window.__ldAv1Block='hardware-av1-kept';
}
}).catch(()=>{});
}catch(_){}}
})();
