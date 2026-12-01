<?php
/**
 * Plugin Name: Gravel God Cookie Consent
 * Description: Geo-gated cookie consent banner with Google Consent Mode v2.
 * Version: 1.2
 *
 * Deployed via: python3 scripts/push_wordpress.py --sync-consent
 *
 * Injects a consent banner + Consent Mode defaults before GA4 fires.
 * When user accepts, updates consent and stores preference in gg_consent cookie.
 * Banner does not appear if consent was previously given.
 *
 * Works alongside gg-ga4.php — GA4 fires on every page but with consent mode
 * controlling what data is actually collected. No script blocking needed.
 *
 * IMPORTANT: Hex values must match tokens.css (source of truth).
 * Mu-plugins can't use var() tokens — hardcode hex with !important.
 * Parity with cookie_consent.py enforced by test_cookie_consent_mu_plugin.py.
 */

if ( ! defined( 'ABSPATH' ) ) {
    exit;
}

/**
 * Set Google Consent Mode defaults BEFORE gtag loads.
 * Must fire at priority 0 (before gg_ga4_tracking at priority 1).
 */
add_action( 'wp_head', 'gg_consent_mode_defaults', 0 );

function gg_consent_mode_defaults() {
    if ( is_admin() ) return;
    if ( current_user_can( 'edit_posts' ) ) return;
    ?>
<script>
window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments)}
var ggConsentStrictTimezones=new Set(["Africa/Ceuta","Asia/Famagusta","Asia/Nicosia","Atlantic/Azores","Atlantic/Canary","America/Cayenne","America/Guadeloupe","America/Marigot","America/Martinique","Arctic/Longyearbyen","Atlantic/Faeroe","Indian/Mayotte","Indian/Reunion","Atlantic/Faroe","Atlantic/Madeira","Atlantic/Reykjavik","Europe/Amsterdam","Europe/Athens","Europe/Belfast","Europe/Berlin","Europe/Bratislava","Europe/Brussels","Europe/Bucharest","Europe/Budapest","Europe/Busingen","Europe/Copenhagen","Europe/Dublin","Europe/Helsinki","Europe/Lisbon","Europe/Ljubljana","Europe/London","Europe/Luxembourg","Europe/Madrid","Europe/Malta","Europe/Mariehamn","Europe/Nicosia","Europe/Oslo","Europe/Paris","Europe/Prague","Europe/Riga","Europe/Rome","Europe/Sofia","Europe/Stockholm","Europe/Tallinn","Europe/Vaduz","Europe/Vienna","Europe/Vilnius","Europe/Warsaw","Europe/Zagreb","Europe/Zurich"]);
var ggConsentTimezone='';var ggConsentTimezoneKnown=false;
try{ggConsentTimezone=Intl.DateTimeFormat().resolvedOptions().timeZone||'';if(ggConsentTimezone){new Intl.DateTimeFormat('en-US',{timeZone:ggConsentTimezone});ggConsentTimezoneKnown=true}}catch(ggConsentTimezoneError){}
var ggConsentLocationless=new Set(["UTC","UCT","GMT","Greenwich","Universal","Zulu"]);
var ggConsentRequiresOptIn=!ggConsentTimezoneKnown||ggConsentLocationless.has(ggConsentTimezone)||/^Etc\//.test(ggConsentTimezone)||ggConsentStrictTimezones.has(ggConsentTimezone);
window.ggConsentRequiresOptIn=ggConsentRequiresOptIn;
var ggConsentAccepted=/(^|; )gg_consent=accepted/.test(document.cookie);
var ggConsentDeclined=/(^|; )gg_consent=declined/.test(document.cookie);
var ggConsentAnalytics=ggConsentAccepted?'granted':ggConsentDeclined?'denied':ggConsentRequiresOptIn?'denied':'granted';
gtag('consent','default',{'analytics_storage':ggConsentAnalytics,'ad_storage':'denied','ad_user_data':'denied','ad_personalization':'denied','wait_for_update':500});
</script>
    <?php
}

/**
 * Inject the cookie consent banner in the footer.
 */
add_action( 'wp_footer', 'gg_cookie_consent_banner', 99 );

function gg_cookie_consent_banner() {
    if ( is_admin() ) return;
    if ( current_user_can( 'edit_posts' ) ) return;
    ?>
<style>
.gg-privacy-choices-footer{padding:8px 16px;background:#59473c;font-family:'Sometype Mono',monospace;display:flex;justify-content:center;gap:12px;flex-wrap:wrap}
.gg-privacy-choices{color:#d4c5b9;font-size:10px;letter-spacing:1px;text-transform:uppercase;text-decoration:underline;text-underline-offset:3px}
.gg-privacy-choices:hover{color:#ffffff}
.gg-privacy-choices:focus-visible{outline:2px solid #4ECDC4;outline-offset:2px}
.gg-consent-banner{position:fixed;bottom:0;left:0;right:0;z-index:9999;background:#59473c;border-top:3px solid #9a7e0a;padding:16px 24px;display:none;align-items:center;justify-content:center;gap:16px;flex-wrap:wrap;font-family:'Sometype Mono',monospace}
.gg-consent-banner.gg-consent-show{display:flex}
.gg-consent-text{color:#d4c5b9;font-size:13px;line-height:1.5;max-width:640px}
.gg-consent-text a{color:#4ECDC4;text-decoration:none}
.gg-consent-text a:hover{color:#ffffff}
.gg-consent-btn{padding:8px 20px;font-family:'Sometype Mono',monospace;font-size:12px;font-weight:700;letter-spacing:1px;text-transform:uppercase;cursor:pointer;border:2px solid;transition:background-color .3s,color .3s,border-color .3s}
.gg-consent-btn:focus-visible{outline:2px solid #4ECDC4;outline-offset:2px}
.gg-consent-accept{background:#178079;color:#ffffff;border-color:#178079}
.gg-consent-accept:hover{background:#59473c;border-color:#178079;color:#178079}
.gg-consent-decline{background:#7d695d;color:#ffffff;border-color:#7d695d}
.gg-consent-decline:hover{background:#59473c;border-color:#7d695d;color:#d4c5b9}
@media(max-width:600px){.gg-consent-banner{padding:10px 16px;gap:10px}.gg-consent-text{font-size:11px;text-align:center}.gg-consent-btn{padding:6px 14px;font-size:11px}}
@media(prefers-reduced-motion:reduce){.gg-consent-btn{transition:none}}
</style>
<footer class="gg-privacy-choices-footer" aria-label="Legal"><a class="gg-privacy-choices" id="gg-privacy-choices" href="/cookies/#privacy-choices">Privacy choices</a><a class="gg-privacy-choices" href="/privacy/">Privacy</a><a class="gg-privacy-choices" href="/terms/">Terms</a></footer>
<div class="gg-consent-banner" id="gg-consent-banner" role="dialog" aria-label="Cookie consent" aria-describedby="gg-consent-desc">
  <p class="gg-consent-text" id="gg-consent-desc">We use cookies for analytics to improve this site. No ads, no tracking across sites. <a href="/cookies/">Learn more</a>.</p>
  <button class="gg-consent-btn gg-consent-accept" id="gg-consent-accept">Accept</button>
  <button class="gg-consent-btn gg-consent-decline" id="gg-consent-decline">Decline</button>
</div>
<script>
(function(){
  if(!window.__ggGaDelegated){
    window.__ggGaDelegated=true;
    document.addEventListener('click',function(e){
      var el=e.target&&e.target.closest?e.target.closest('[data-ga]'):null;
      if(!el||typeof gtag!=='function')return;
      var evt=el.dataset&&el.dataset.ga;
      if(!evt)return;
      gtag('event',evt,{brand:'gravel-god',surface:el.dataset.gaSurface||el.dataset.gaLabel||'',race_slug:el.dataset.gaRace||'',discipline:el.dataset.gaDiscipline||el.dataset.discipline||'gravel',link_url:el.href||el.getAttribute('href')||''});
    });
  }
  var b=document.getElementById('gg-consent-banner');
  var p=document.getElementById('gg-privacy-choices');
  if(!b)return;
  var tid;var autoPending=false;
  function cancelAutoShow(){
    if(!autoPending)return;autoPending=false;
    clearTimeout(tid);
    window.removeEventListener('scroll',showBanner);
  }
  function showBanner(){
    cancelAutoShow();
    b.classList.add('gg-consent-show');
  }
  if(p){p.addEventListener('click',function(e){e.preventDefault();showBanner()})}
  if(!/(^|; )gg_consent=/.test(document.cookie)&&window.ggConsentRequiresOptIn!==false){
    /* Delay showing: 3s timeout OR first scroll, whichever comes first */
    autoPending=true;
    window.addEventListener('scroll',showBanner,{passive:true,once:true});
    tid=setTimeout(showBanner,3000);
  }
  document.getElementById('gg-consent-accept').addEventListener('click',function(){
    document.cookie='gg_consent=accepted;path=/;max-age=31536000;SameSite=Lax;Secure';
    if(typeof gtag==='function'){gtag('consent','update',{'analytics_storage':'granted'})}
    b.classList.remove('gg-consent-show');
  });
  document.getElementById('gg-consent-decline').addEventListener('click',function(){
    document.cookie='gg_consent=declined;path=/;max-age=31536000;SameSite=Lax;Secure';
    if(typeof gtag==='function'){gtag('consent','update',{'analytics_storage':'denied'})}
    b.classList.remove('gg-consent-show');
  });
})();
</script>
    <?php
}
