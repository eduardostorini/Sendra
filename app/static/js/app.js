// Keep automatic detection separate from the explicit, browser-specific override.
const detectedZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
if (detectedZone && !document.cookie.split('; ').includes('sendra_detected_timezone=' + detectedZone)) {
    document.cookie = 'sendra_detected_timezone=' + detectedZone + '; Path=/; SameSite=Lax';
}

function sendraApp(){return{collapsed:localStorage.sidebar==='collapsed',dark:localStorage.theme==='dark',mobileMenu:false,saveSidebar(){localStorage.sidebar=this.collapsed?'collapsed':'expanded'},toggleTheme(){this.dark=!this.dark;localStorage.theme=this.dark?'dark':'light';setTimeout(()=>lucide.createIcons(),0)}}}
function fileUpload(){return{file:null,drag:false,pick(file){this.file=file;this.drag=false;const input=this.$root.querySelector('input[type=file]');if(file&&input.files[0]!==file){const dt=new DataTransfer();dt.items.add(file);input.files=dt.files}},formatSize(bytes){return bytes<1048576?(bytes/1024).toFixed(1)+' KB':(bytes/1048576).toFixed(1)+' MB'}}}
function copyText(text){navigator.clipboard.writeText(text);}
document.addEventListener('DOMContentLoaded',()=>lucide.createIcons());document.body.addEventListener('htmx:afterSwap',()=>lucide.createIcons());

