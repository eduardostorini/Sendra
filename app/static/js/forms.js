function formStudio(){
  const contactFields = [
    ['Nome', 'user', 'first_name', 'Digite seu nome'],
    ['Empresa', 'building-2', 'company_name', 'Nome da empresa'],
    ['Setor', 'factory', 'industry', 'Ex.: Tecnologia'],
    ['Sobrenome', 'user-round', 'last_name', 'Digite seu sobrenome'],
    ['E-mail', 'mail', 'email', 'nome@empresa.com', 'email'],
    ['Telefone', 'phone', 'phone', '(11) 0000-0000', 'tel'],
    ['Celular', 'smartphone', 'mobile_phone', '(11) 90000-0000', 'tel'],
    ['Cargo', 'briefcase', 'job_title', 'Seu cargo'],
    ['Departamento', 'network', 'department', 'Ex.: Comercial'],
    ['Site', 'globe', 'website', 'https://empresa.com', 'url'],
    ['Cidade', 'map-pin', 'city', 'Sua cidade'],
    ['Estado', 'map', 'state', 'Seu estado'],
    ['País', 'flag', 'country', 'Seu país']
  ].map(([name, icon, contactKey, placeholder, inputType = 'text']) => ({
    name, icon, contactKey, placeholder, inputType, id: contactKey
  }));
  const standardFields = [
    ['Captcha', 'shield-check', 'captcha'],
    ['Checkbox group', 'list-checks', 'checkbox'],
    ['Company Lookup', 'building-2', 'company'],
    ['Date', 'calendar', 'date'],
    ['Date/Time', 'calendar-clock', 'datetime-local'],
    ['Description area', 'align-left', 'description'],
    ['Email', 'at-sign', 'email'],
    ['File', 'paperclip', 'file'],
    ['HTML area', 'code-2', 'html'],
    ['Hidden', 'eye-off', 'hidden'],
    ['Number', 'hash', 'number'],
    ['Page break', 'panel-top-close', 'page'],
    ['Password', 'key-round', 'password'],
    ['Phone', 'phone', 'tel'],
    ['Radio group', 'circle-dot', 'radio'],
    ['Rating', 'star', 'rating'],
    ['Select: Country', 'globe-2', 'country'],
    ['Select: Single choice', 'list-filter', 'select'],
    ['Slider', 'sliders-horizontal', 'range'],
    ['Text: Paragraph', 'text', 'textarea'],
    ['Text: Short answer', 'type', 'text'],
    ['URL', 'link', 'url']
  ].map(([name, icon, inputType], id) => ({id, name, inputType, icon}));
  const fields = [...contactFields, ...standardFields];
  const actions = [
    ["Add to company's score", 'building-2', 'Score change'],
    ["Adjust contact's points", 'gauge', 'Points change'],
    ["Modify contact's segments", 'layers', 'Segments to add', 'Segments to remove'],
    ["Modify contact's tags", 'tags', 'Tags to add', 'Tags to remove'],
    ['Record UTM Tags', 'badge-percent', 'Capture campaign attribution'],
    ['Remove contact from do not contact list', 'user-check', 'Restore contact permissions'],
    ['Update contact', 'contact-round', 'Contact field', 'New value'],
    ['Download an asset', 'download', 'Asset URL'],
    ['Post results to another form', 'send-horizontal', 'Form URL'],
    ['Push contact to integration', 'plug-zap', 'Integration'],
    ['Send email to contact', 'mail', 'Email template'],
    ['Send email to user', 'mail-check', 'Email template', 'User email'],
    ['Send form results', 'file-output', 'Email the submitted form data']
  ].map(([name, icon, help, secondary], id) => ({id, name, icon, help, secondary}));
  const publication = JSON.parse(document.getElementById('studio-publication').textContent);
  const draftKey = 'sendra.forms.draft.v1' + (publication.workspace === 'default' ? '' : '.' + publication.workspace);
  const defaults = {
    name: '', description: '', customCss: '', style: 'default', submit: 'message',
    submitLabel: 'Submit', message: 'Thank you! Your form has been submitted.',
    redirectUrl: '', emailListId: '', selectedFields: [], selectedActions: []
  };
  return {
    publication, siteBase:location.origin, publishing:false, installNotice:'', installError:false,
    ...defaults, fields, actions, tab: 'details', fieldSearch: '', activeId: null,
    actionMenu: false, resultsOpen: false, preview: false, notice: '', nextFieldId: 1,
    editing: {}, insertOpen: false, page: 0, completed: false,
    countries: [], companies: [], challenge: 0,
    emailLists: [], pendingList: '', loadingLists: false,
    init() {
      const names = new Intl.DisplayNames(['en'], {type:'region', fallback:'none'});
      this.countries = this.$refs.countries.textContent.trim().split(' ').map(code => names.of(code)).sort();
      try {
        const draft = publication.definition || JSON.parse(localStorage.getItem(draftKey));
        if (!draft) return;
        for (const key of Object.keys(defaults)) {
          if (key in draft) this[key] = draft[key];
        }
        for (const field of this.selectedFields) {
          const spec = fields.find(item => item.name === field.name);
          field.inputType ??= spec?.inputType || 'text';
          field.options ??= 'Option 1\nOption 2';
        }
        for (const item of this.selectedActions) {
          const spec = actions.find(action => action.name === item.name);
          if (spec) Object.assign(item, spec);
        }
        this.activeId = this.selectedFields[0]?.id;
        this.nextFieldId = Math.max(0, ...this.selectedFields.map(field => field.id)) + 1;
        this.refresh();
      } catch {
        this.notify('Could not load the local draft.');
      }
    },
    notify(message) {
      this.notice = message;
      clearTimeout(this.noticeTimer);
      this.noticeTimer = setTimeout(() => this.notice = '', 3500);
    },
    get installedUrl() {
      if (!this.publication.active || !this.publication.path) return '';
      try {
        const base = new URL(this.siteBase);
        if (!['http:', 'https:'].includes(base.protocol) || base.username || base.password ||
            base.search || base.hash) return '';
        return base.href.replace(/\/+$/, '') + this.publication.path;
      } catch { return ''; }
    },
    get localAddress() {
      if (!this.installedUrl) return false;
      const address = new URL(this.installedUrl);
      return address.protocol !== 'https:' || ['localhost','[::1]','127.0.0.1'].includes(address.hostname);
    },
    get installCode() {
      if (!this.installedUrl) return '';
      const frame = document.createElement('iframe');
      frame.src = this.installedUrl;
      frame.title = this.publication.definition.name;
      frame.width = '100%';
      frame.height = String(Math.min(1200, 260 + 100 * this.publication.definition.selectedFields.length));
      frame.style.border = '0';
      frame.loading = 'lazy';
      return frame.outerHTML;
    },
    get hasEmailField() {
      return this.selectedFields.some(field => field.contactKey === 'email' || field.inputType === 'email');
    },
    async openInstall() {
      this.installNotice = '';
      this.installError = false;
      const needsName = !this.name.trim();
      if (needsName) {
        this.name = this.publication.definition?.name || (this.hasEmailField ? 'Contact form' : 'Website form');
      }
      await this.$nextTick();
      this.$refs.installDialog.showModal();
      if (needsName) {
        this.$refs.installName.focus();
        this.$refs.installName.select();
      }
      try {
        const response = await fetch('/s/forms/lists', {cache:'no-store'});
        if (!response.ok) throw Error();
        this.emailLists = await response.json();
        await this.$nextTick();
        this.$refs.installDialog.querySelector('select').value = this.emailListId;
      } catch {
        this.installError = true;
        this.installNotice = 'Could not load contact lists. Try again.';
      }
    },
    async copyInstall(input) {
      try {
        await navigator.clipboard.writeText(input.value);
        this.installError = false;
        this.installNotice = 'Copied to clipboard.';
      } catch {
        input.focus();
        input.select();
        this.installNotice = 'Press Ctrl+C or ⌘C to copy the selection.';
      }
    },
    async publishSite(unpublish=false) {
      if (this.publishing || (unpublish && !confirm('Stop accepting submissions on every website using this form?'))) return;
      if (!unpublish) {
        this.name = this.name.trim();
        if (!this.name || this.name.length > 120) {
          this.installError = true;
          this.installNotice = 'Enter a form name of up to 120 characters.';
          this.$refs.installName.focus();
          return;
        }
      }
      this.publishing = true;
      this.installError = false;
      this.installNotice = '';
      const definition = {};
      for (const key of Object.keys(defaults)) definition[key] = this[key];
      try {
        const response = await fetch('/s/forms/publish', {
          method:'POST',
          headers:{'Content-Type':'application/json','X-CSRFToken':document.querySelector('meta[name="csrf-token"]').content},
          body: JSON.stringify({id:this.publication.id, revision:this.publication.revision, definition, unpublish})
        });
        const result = await response.json();
        if (!response.ok) throw Error(result.error || 'Could not publish this form.');
        this.publication = {...result, definition:JSON.parse(JSON.stringify(definition))};
        history.replaceState(null, '', '?form=' + result.id);
        this.installNotice = unpublish ? 'Form offline. Previous responses are still available.' : 'Published. Your installation code is ready.';
        this.$refs.installDialog.scrollTop = 0;
      } catch (error) {
        this.installError = true;
        this.installNotice = error instanceof SyntaxError ? 'Reload the editor and try again.' : error.message;
      } finally {
        this.publishing = false;
      }
    },
    async openSave() {
      this.loadingLists = true;
      try {
        const response = await fetch('/s/forms/lists', {cache: 'no-store'});
        if (!response.ok) throw new Error();
        this.emailLists = await response.json();
        await this.$nextTick();
        this.pendingList = this.emailLists.some(list => list.id === this.emailListId)
          ? this.emailListId : '';
        this.$refs.saveDialog.showModal();
      } catch {
        this.notify('Could not load contact lists. Try again.');
      } finally {
        this.loadingLists = false;
      }
    },
    saveDraft() {
      if (this.pendingList && !this.emailLists.some(list => list.id === this.pendingList)) return;
      const draft = {};
      for (const key of Object.keys(defaults)) draft[key] = this[key];
      try {
        draft.emailListId = this.pendingList;
        localStorage.setItem(draftKey, JSON.stringify(draft));
        this.emailListId = this.pendingList;
        this.$refs.saveDialog.close();
        this.notify('Draft saved in this browser');
      } catch {
        this.$refs.saveDialog.close();
        this.notify('Could not save the draft in this browser.');
      }
    },
    get filteredFields() {
      const normalize = value => value.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
      const term = normalize(this.fieldSearch.trim());
      return this.fields.filter(field => normalize(field.name).includes(term));
    },
    focusLabel(id, select = false) {
      this.activeId = id;
      this.$nextTick(() => {
        const input = this.$root.querySelector('#field-label-' + id);
        if (!input) return;
        input.focus();
        if (select) input.select();
      });
    },
    refresh() {
      this.$nextTick(() => window.lucide?.createIcons());
    },
    get mergeFields() {
      return this.selectedFields.filter(field =>
        !['page','description','html','captcha','password'].includes(field.inputType)
      );
    },
    async lookup(term) {
      this.searchRequest?.abort();
      this.companies = [];
      if (!term.trim()) return;
      this.searchRequest = new AbortController();
      try {
        const response = await fetch('/s/forms/companies?q=' + encodeURIComponent(term),
          {signal: this.searchRequest.signal});
        if (!response.ok) throw new Error();
        this.companies = await response.json();
      } catch (error) {
        if (error.name !== 'AbortError') this.notify('Company lookup unavailable');
      }
    },
    choices(field) {
      if (field.inputType === 'country') return this.countries;
      return (field.options || '').split('\n').map(item => item.trim()).filter(Boolean);
    },
    openPreview() {
      this.page = 0;
      this.completed = false;
      this.challenge = 1 + Math.floor(Math.random() * 9);
      this.preview = true;
      this.$nextTick(() => this.$refs.panel.scrollTop = 0);
    },
    get pages() {
      const pages = [[]];
      for (const field of this.selectedFields) {
        if (field.inputType === 'page') pages.push([]);
        else pages.at(-1).push(field);
      }
      return pages;
    },
    advance() {
      if (this.page < this.pages.length - 1) this.page++;
      else this.completed = true;
      this.$refs.panel.scrollTop = 0;
    },
    addField(field) {
      const id = this.nextFieldId++;
      this.selectedFields.push({
        ...field, id, label: field.inputType === 'text' && !field.contactKey ? '' : field.name,
        help: '', placeholder: field.placeholder || '', options: 'Option 1\nOption 2',
        min: 0, max: 100, required: false
      });
      this.focusLabel(id, true);
      this.refresh();
    },
    addAction(action) {
      this.actionMenu = false;
      const current = this.selectedActions.find(item => item.name === action.name);
      if (action.name === 'Send form results') {
        this.editResults(current || action);
      } else if (!current) {
        this.selectedActions.push({...action, value: '', secondaryValue: ''});
      }
      this.refresh();
    },
    editResults(action) {
      this.editing = {
        title: '', description: '', subject: '', message: '', reply: false,
        owner: false, contact: false, ...action
      };
      this.insertOpen = false;
      this.resultsOpen = true;
      this.$nextTick(() => this.$refs.actionName.focus());
    },
    saveResults() {
      const index = this.selectedActions.findIndex(item => item.name === this.editing.name);
      if (index < 0) this.selectedActions.push({...this.editing});
      else this.selectedActions.splice(index, 1, {...this.editing});
      this.resultsOpen = false;
      this.refresh();
    },
    insertText(prefix, suffix = '') {
      const box = this.$refs.bodyText;
      const start = box.selectionStart;
      const selection = box.value.slice(start, box.selectionEnd);
      box.setRangeText(prefix + selection + suffix, start, box.selectionEnd, 'end');
      this.editing.message = box.value;
      this.insertOpen = false;
      box.focus();
      if (suffix) box.setSelectionRange(start + prefix.length, start + prefix.length + selection.length);
    }
  };
}
document.addEventListener('alpine:initialized',()=>setTimeout(()=>lucide.createIcons(),0));
