/**
 * HYBO-CityInsideOut: Core Application State, Authentication Animation & Navigation
 * Zero Vercel dependencies - Native Modern Vanilla JS
 */

const HYBO = {
  currentUser: null,
  token: localStorage.getItem('hybo_token') || null,
  districts: [],
  departments: [],
  rtoOffices: [],
  currentLanguage: 'en',
  authVersion: 0,
  activeAuthTab: 'login', // 'login' | 'register'
  activeAuthRole: 'citizen', // 'citizen' | 'official'
  portalDirectoryData: null,

  init() {
    CivicConnect.init();
    this.setupEventListeners();
    this.restoreSession();
    this.loadAuthOptions();
    this.loadDistricts();
    this.loadDepartments();
    this.loadTransportOverview();
    this.loadPortalDirectoryData();
    this.loadPublicAdvisories();
    this.checkSystemHealth();
  },

  async loadPublicAdvisories() {
    const strip = document.getElementById('public-advisories-strip');
    if (!strip) return;
    try {
      const res = await fetch('/api/advisories/public?limit=4');
      if (!res.ok) return;
      const items = await res.json();
      if (!items.length) {
        strip.classList.add('hidden');
        strip.innerHTML = '';
        return;
      }
      strip.classList.remove('hidden');
      strip.innerHTML = '';
      items.forEach(item => {
        const pill = document.createElement('div');
        pill.className = `public-advisory-pill ${item.severity === 'critical' ? 'critical' : ''}`;
        const strong = document.createElement('strong');
        strong.textContent = `📢 [${item.district}] ${item.title}`;
        const p = document.createElement('div');
        p.style.marginTop = '0.2rem';
        p.textContent = item.advisory_text;
        pill.appendChild(strong);
        pill.appendChild(p);
        strip.appendChild(pill);
      });
    } catch {
      // Optional public advisory banner
    }
  },

  async checkSystemHealth() {
    try {
      const res = await fetch('/api/health');
      if (res.ok) {
        const data = await res.json();
        const badge = document.getElementById('ai-engine-badge');
        if (badge) {
          if (data.active_llm && data.active_llm.toLowerCase().includes('ollama')) {
            badge.innerHTML = `<span>🦙</span><span>Ollama ${data.ollama_model || 'qwen3:8b'}</span>`;
            badge.title = `Active Local LLM Engine: Ollama ${data.ollama_model} (Connected: ${data.ollama_connected})`;
          } else if (data.active_llm && data.active_llm.toLowerCase().includes('gemini')) {
            badge.innerHTML = `<span>✨</span><span>${data.active_llm}</span>`;
            badge.title = `Active Cloud LLM: ${data.active_llm}`;
          } else {
            badge.innerHTML = `<span>🤗</span><span>${data.active_llm || 'HF Inference'}</span>`;
            badge.title = `Active Remote LLM: ${data.active_llm}`;
          }
        }
      }
    } catch (e) {
      console.warn('Health check failed', e);
    }
  },

  setupEventListeners() {
    // Navigation Tabs
    document.querySelectorAll('.nav-tab-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const tabTarget = btn.getAttribute('data-tab');
        this.switchTab(tabTarget);
      });
    });

    window.addEventListener('storage', (event) => {
      if (event.storageArea !== localStorage || (event.key !== 'hybo_token' && event.key !== null)) return;
      ++this.authVersion;
      this.token = localStorage.getItem('hybo_token');
      this.currentUser = null;
      this.updateUserUI(null);
      this.restoreSession();
    });

    window.addEventListener('pageshow', event => {
      if (!event.persisted || this.token === localStorage.getItem('hybo_token')) return;
      ++this.authVersion;
      this.token = localStorage.getItem('hybo_token');
      this.currentUser = null;
      this.updateUserUI(null);
      this.restoreSession();
    });

    // District Search Filter in Directory Table
    const searchInput = document.getElementById('district-search');
    if (searchInput) {
      searchInput.addEventListener('input', (e) => {
        this.filterDistricts(e.target.value);
      });
    }

    // RTO Code Search Filter
    const rtoSearchInput = document.getElementById('rto-search-input');
    if (rtoSearchInput) {
      rtoSearchInput.addEventListener('input', (e) => {
        this.filterRtoCodes(e.target.value);
      });
    }

    // Role Quick Switcher for convenient testing
    const roleSelect = document.getElementById('quick-role-select');
    if (roleSelect) {
      roleSelect.addEventListener('change', (e) => {
        this.quickLoginAs(e.target.value);
      });
    }

    // Telangana Logo Click -> Opens Government Portal Directory
    const brandLogo = document.getElementById('hybo-brand-logo-btn');
    if (brandLogo) {
      brandLogo.addEventListener('click', () => {
        this.openPortalDirectory();
      });
    }

    // Escape key closes modals
    window.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        this.closeAuthModal();
        this.closePortalDirectory();
        if (typeof TelanganaMap !== 'undefined' && document.getElementById('district-page-view')?.style.display === 'block') {
          TelanganaMap.closeDistrictPage();
        }
      }
    });
  },

  switchTab(tabId) {
    document.querySelectorAll('.nav-tab-btn').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));

    const activeBtn = document.querySelector(`.nav-tab-btn[data-tab="${tabId}"]`);
    const activePane = document.getElementById(`tab-${tabId}`);

    if (activeBtn) activeBtn.classList.add('active');
    if (activePane) activePane.classList.add('active');

    // Trigger tab-specific loaders
    if (tabId === 'civicconnect') {
      CivicConnect.reload();
    } else if (tabId === 'admin' && typeof AdminModule !== 'undefined') {
      AdminModule.loadPendingOfficials();
      AdminModule.loadAuditLogs();
      AdminModule.loadSystemConfig();
      AdminModule.loadDocuments();
    } else if (tabId === 'official' && typeof AdminModule !== 'undefined') {
      AdminModule.loadOfficialConsole();
      AdminModule.loadOfficialDocuments();
    } else if (tabId === 'transportation' && typeof TransportationMap !== 'undefined') {
      TransportationMap.init();
    }
  },

  async restoreSession() {
    if (!this.token) {
      this.updateUserUI(null);
      return;
    }
    const token = this.token;
    try {
      const res = await fetch('/api/auth/me', {
        headers: { 'Authorization': `Bearer ${this.token}` }
      });
      if (res.ok) {
        const user = await res.json();
        if (token !== this.token) return;
        this.currentUser = user;
        this.updateUserUI(user);
      } else if (token === this.token) {
        this.logout();
      }
    } catch (e) {
      console.warn("Session restore offline or failed:", e);
    }
  },

  updateUserUI(user) {
    CivicConnect.syncSession();
    if (this.returnToCivic && user?.role === 'CITIZEN' && user.status === 'active') {
      this.switchTab('civicconnect');
      if (this.pendingDistrict) CivicConnect.useDistrict(this.pendingDistrict);
      this.pendingDistrict = null;
    }
    const roleBadge = document.getElementById('current-user-role-badge');
    const authActionBtn = document.getElementById('auth-action-btn');
    const roleSelect = document.getElementById('quick-role-select');

    if (user) {
      const isPending = user.role === 'OFFICIAL' && user.status === 'pending_verification';
      const roleText = isPending ? 'OFFICIAL (PENDING)' : user.role;
      roleBadge.textContent = `👤 ${user.full_name.split(' ')[0]} [${roleText}]`;
      roleBadge.className = `pill-badge role ${isPending ? 'badge-warning' : 'badge-info'}`;
      authActionBtn.textContent = 'Sign Out';
      authActionBtn.onclick = () => this.logout();

      if (roleSelect) {
        if (user.role === 'ADMIN') roleSelect.value = 'admin';
        else if (user.role === 'OFFICIAL' && !isPending) {
          roleSelect.value =
            user.department === 'Telangana Transport Department' ? 'official_transport'
            : user.department === 'Southern Power Distribution Company of Telangana' ? 'official_electricity'
            : 'official_verified';
        }
        else if (user.role === 'OFFICIAL' && isPending) roleSelect.value = 'official_pending';
        else roleSelect.value = 'citizen';
      }
    } else {
      roleBadge.textContent = '👤 Citizen (Public)';
      roleBadge.className = 'pill-badge role';
      authActionBtn.textContent = 'Sign In / Register';
      authActionBtn.onclick = () => this.openAuthModal('login');
      if (roleSelect) roleSelect.value = '';
    }
    if (typeof AdminModule !== 'undefined') {
      AdminModule.loadOfficialConsole();
      AdminModule.loadOfficialDocuments();
    }
  },

  async loadAuthOptions() {
    try {
      const res = await fetch('/api/auth/options', {cache: 'no-store'});
      if (!res.ok) return;
      this.demoAccounts = (await res.json()).demo_accounts;
      document.getElementById('quick-role-select').classList.toggle('hidden', !this.demoAccounts?.citizen);
    } catch {
      // The ordinary sign-in form works without demo shortcuts.
    }
  },

  quickLoginAs(roleKey) {
    const account = this.demoAccounts?.[roleKey];
    if (account) this.signIn(account.email, account.password);
  },

  async signIn(email, password) {
    if (!email || !password) {
      this.showToast('Enter your email and password.', 'error');
      return;
    }
    const version = ++this.authVersion;
    try {
      const res = await fetch('/api/auth/login', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({email, password})
      });
      const data = await res.json();
      if (version !== this.authVersion) return;
      if (!res.ok) throw new Error(data.detail || 'Sign-in failed.');
      this.token = data.access_token;
      localStorage.setItem('hybo_token', this.token);
      this.currentUser = {id: data.user_id, email: data.email, full_name: data.full_name,
        role: data.role, status: data.status, department: data.department, district: data.district};
      this.updateUserUI(this.currentUser);
      this.closeAuthModal();
      this.showToast('Signed in as ' + data.full_name + '.');
      if (typeof AdminModule !== 'undefined') AdminModule.loadDocuments();
    } catch (error) {
      if (version === this.authVersion) this.showToast(error.message, 'error');
    }
  },

  logout() {
    this.closeAuthModal();
    this.token = null;
    this.currentUser = null;
    localStorage.removeItem('hybo_token');
    this.updateUserUI(null);
    this.showToast('Signed out. Public citizen view enabled.');
  },

  // ==============================================================================
  // ANIMATED AUTHENTICATION INTERACTION (MAP-LEFT / AUTH-RIGHT & BACKDROP BLUR)
  // ==============================================================================

  reportInDistrict(name) {
    TelanganaMap.closeDistrictPage();
    this.switchTab('civicconnect');
    if (this.currentUser?.role === 'CITIZEN' && this.currentUser.status === 'active') {
      CivicConnect.useDistrict(name);
    } else if (!this.currentUser) {
      this.openAuthModal('login', 'citizen');
      this.pendingDistrict = name;
    }
  },

  openAuthModal(initialTab = 'login', initialRole = 'citizen') {
    this.returnToCivic = document.getElementById('tab-civicconnect').classList.contains('active');
    this.switchTab('citizen');
    // If viewing a district page, return to home map first
    if (typeof TelanganaMap !== 'undefined' && document.getElementById('district-page-view')?.style.display === 'block') {
      TelanganaMap.closeDistrictPage();
    }

    const stageSection = document.getElementById('map-auth-stage-section');
    const backdrop = document.getElementById('stage-backdrop-overlay');
    const stageContainer = document.getElementById('stage-container');

    if (stageSection) stageSection.classList.add('auth-active-mode');
    if (stageContainer) stageContainer.classList.add('state-auth-active');
    if (backdrop) backdrop.classList.add('visible');

    // Scroll smoothly to map stage so user focuses on the interaction
    stageSection?.scrollIntoView({ behavior: 'smooth', block: 'start' });

    this.setAuthMode(initialTab, initialRole);
  },

  closeAuthModal() {
    ++this.authVersion;
    for (const role of ['citizen', 'official']) {
      document.getElementById('login-' + role + '-pass').value = '';
    }
    this.pendingDistrict = null;
    this.returnToCivic = false;
    const stageSection = document.getElementById('map-auth-stage-section');
    const backdrop = document.getElementById('stage-backdrop-overlay');
    const stageContainer = document.getElementById('stage-container');

    if (stageSection) stageSection.classList.remove('auth-active-mode');
    if (stageContainer) stageContainer.classList.remove('state-auth-active');
    if (backdrop) backdrop.classList.remove('visible');
  },

  setAuthMode(tab, role) {
    ++this.authVersion;
    this.activeAuthTab = tab;
    this.activeAuthRole = role;

    // Toggle tab header buttons (LOGIN | REGISTER)
    const btnLogin = document.getElementById('auth-switch-login');
    const btnRegister = document.getElementById('auth-switch-register');
    if (btnLogin) btnLogin.classList.toggle('active', tab === 'login');
    if (btnRegister) btnRegister.classList.toggle('active', tab === 'register');

    // Toggle role radio pills (CITIZEN | OFFICIAL)
    const roleCit = document.getElementById('auth-role-citizen');
    const roleOff = document.getElementById('auth-role-official');
    if (roleCit) roleCit.classList.toggle('active', role === 'citizen');
    if (roleOff) roleOff.classList.toggle('active', role === 'official');

    // Display appropriate form
    document.getElementById('form-citizen-login')?.classList.toggle('hidden', !(tab === 'login' && role === 'citizen'));
    document.getElementById('form-citizen-register')?.classList.toggle('hidden', !(tab === 'register' && role === 'citizen'));
    document.getElementById('form-official-login')?.classList.toggle('hidden', !(tab === 'login' && role === 'official'));
    document.getElementById('form-official-register')?.classList.toggle('hidden', !(tab === 'register' && role === 'official'));
  },

  // ==============================================================================
  // TELANGANA GOVERNMENT PORTAL DIRECTORY MODAL
  // ==============================================================================

  async loadPortalDirectoryData() {
    try {
      const res = await fetch('/api/portals/directory');
      if (res.ok) {
        this.portalDirectoryData = await res.json();
      }
    } catch (e) {
      console.warn("Could not load portals directory:", e);
    }
  },

  openPortalDirectory() {
    const modal = document.getElementById('portals-directory-modal');
    if (!modal) return;
    this.renderPortalDirectory(this.portalDirectoryData);
    modal.classList.add('open');
  },

  closePortalDirectory() {
    const modal = document.getElementById('portals-directory-modal');
    if (modal) modal.classList.remove('open');
  },

  renderPortalDirectory(data) {
    if (!data) return;
    const deptList = document.getElementById('portal-dir-departments');
    const distList = document.getElementById('portal-dir-districts');

    if (deptList && data.departments) {
      deptList.innerHTML = data.departments.map(d => `
        <div class="dir-item-card">
          <div class="dir-item-header">
            <strong>${d.name} (${d.code})</strong>
            <span class="badge badge-primary">${d.category}</span>
          </div>
          <p style="font-size: 0.8rem; color: var(--text-muted); margin: 0.25rem 0;">${d.head_office_address || ''}</p>
          <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 0.5rem;">
            <span style="font-size: 0.8rem;">📞 <strong>${d.toll_free_number || 'N/A'}</strong></span>
            <a href="${d.official_portal}" target="_blank" class="btn btn-primary" style="padding: 0.25rem 0.55rem; font-size: 0.75rem;">
              Visit Portal ↗
            </a>
          </div>
        </div>
      `).join('');
    }

    if (distList && data.district_portals) {
      distList.innerHTML = data.district_portals.map(d => `
        <div class="dir-item-card">
          <div class="dir-item-header">
            <strong>${d.name} Collectorate</strong>
            <span class="badge badge-info">HQ: ${d.headquarters}</span>
          </div>
          <p style="font-size: 0.82rem; color: var(--text-primary); font-weight: 600; margin: 0.25rem 0;">Collector: ${d.collector_name || 'Collector & DM'}</p>
          ${d.collector_email ? `<p style="font-size: 0.75rem; color: var(--text-muted); margin: 0.15rem 0;">✉️ ${d.collector_email}</p>` : ''}
          ${d.police_chief_name ? `<p style="font-size: 0.75rem; color: var(--text-secondary); margin: 0.15rem 0;">👮 ${d.police_chief_desig || 'Police'}: ${d.police_chief_name}</p>` : ''}
          <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 0.5rem;">
            <span style="font-size: 0.8rem;">📞 ${d.helpline_number}</span>
            <a href="${d.portal_url}" target="_blank" class="btn btn-secondary" style="padding: 0.25rem 0.55rem; font-size: 0.75rem;">
              District Portal ↗
            </a>
          </div>
        </div>
      `).join('');
    }
  },

  filterPortalDirectory(query) {
    const q = query.toLowerCase().trim();
    if (!this.portalDirectoryData) return;

    const filtered = {
      ...this.portalDirectoryData,
      departments: this.portalDirectoryData.departments.filter(d =>
        d.name.toLowerCase().includes(q) || d.code.toLowerCase().includes(q) || d.category.toLowerCase().includes(q)
      ),
      district_portals: this.portalDirectoryData.district_portals.filter(d =>
        d.name.toLowerCase().includes(q) || d.headquarters.toLowerCase().includes(q) || (d.collector_name && d.collector_name.toLowerCase().includes(q))
      )
    };
    this.renderPortalDirectory(filtered);
  },

  // ==============================================================================
  // DISTRICTS & DEPARTMENTS DIRECTORY
  // ==============================================================================

  async loadDistricts() {
    try {
      const res = await fetch('/api/districts');
      if (res.ok) {
        this.districts = await res.json();
        this.renderDistricts(this.districts);
        document.getElementById('civic-district-names').replaceChildren(...this.districts.map(d => new Option(d.name)));
      }
    } catch (e) {
      console.warn("Districts load failed:", e);
    }
  },

  renderDistricts(items) {
    const tbody = document.getElementById('districts-table-body');
    if (!tbody) return;
    tbody.innerHTML = '';

    items.forEach((d, i) => {
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td><strong>#${d.district_no || d.district_id || i+1}</strong></td>
        <td><strong>${d.name}</strong></td>
        <td>${d.headquarters}</td>
        <td>
          <div style="font-weight: 600; color: var(--text-primary); font-size: 0.85rem;">${d.collector_name || 'District Collector, IAS'}</div>
          ${d.collector_email ? `<div style="font-size: 0.72rem; color: var(--text-muted);"><a href="mailto:${d.collector_email}" style="color: inherit; text-decoration: none;">✉️ ${d.collector_email}</a></div>` : ''}
        </td>
        <td><span class="badge badge-info">${d.zone || 'Telangana'}</span></td>
        <td><a href="tel:${d.helpline_number || d.collector_phone}" style="color: var(--primary); text-decoration: none; font-weight: 600;">📞 ${d.helpline_number || d.collector_phone}</a></td>
        <td>
          <div style="display: flex; gap: 0.35rem;">
            <button class="btn btn-primary" style="padding: 0.25rem 0.55rem; font-size: 0.75rem;" onclick="TelanganaMap.openDistrictPage('${d.name.toLowerCase().replace(/[\s_]+/g, '-')}')">
              District View 🏛️
            </button>
            <a href="${d.portal_url}" target="_blank" class="btn btn-secondary" style="padding: 0.25rem 0.55rem; font-size: 0.75rem;">
              Portal ↗
            </a>
          </div>
        </td>
      `;
      tbody.appendChild(tr);
    });
  },

  filterDistricts(query) {
    const q = query.toLowerCase().trim();
    const filtered = this.districts.filter(d => 
      d.name.toLowerCase().includes(q) || 
      d.headquarters.toLowerCase().includes(q) ||
      (d.zone && d.zone.toLowerCase().includes(q)) ||
      (d.collector_name && d.collector_name.toLowerCase().includes(q)) ||
      (d.additional_collector_name && d.additional_collector_name.toLowerCase().includes(q)) ||
      (d.police_chief_name && d.police_chief_name.toLowerCase().includes(q))
    );
    this.renderDistricts(filtered);
  },

  async loadDepartments() {
    try {
      const res = await fetch('/api/departments');
      if (res.ok) {
        this.departments = await res.json();
        this.renderDepartments(this.departments);
      }
    } catch (e) {
      console.warn("Departments load failed:", e);
    }
  },

  async loadTransportOverview() {
    try {
      const res = await fetch('/api/transport/overview');
      if (res.ok) {
        const data = await res.json();
        this.rtoOffices = data.rto_offices || [];
        this.renderTransportServices(data.key_services || []);
        this.renderRtoCodes(this.rtoOffices);
      }
    } catch (e) {
      console.warn("Transport overview load failed:", e);
    }
  },

  renderTransportServices(services) {
    const container = document.getElementById('transport-services-grid');
    if (!container) return;
    container.innerHTML = '';

    services.forEach(svc => {
      const card = document.createElement('div');
      card.className = 'service-card';
      card.innerHTML = `
        <div>
          <div class="service-card-header">
            <span class="service-dept-tag">${svc.agency}</span>
            <span class="badge badge-success">Active</span>
          </div>
          <h3>${svc.title}</h3>
          <p>${svc.description}</p>
          <div class="service-contact-info">
            <div>📞 Helpline: <strong>${svc.helpline}</strong></div>
            <div>🌐 Portal: <a href="${svc.portal_url}" target="_blank">${svc.portal_url.replace('https://', '')}</a></div>
          </div>
        </div>
        <div style="display: flex; gap: 0.5rem; margin-top: 0.75rem;">
          <a href="${svc.portal_url}" target="_blank" class="btn btn-primary" style="flex-grow: 1; font-size: 0.75rem;">
            Open Portal ↗
          </a>
          <button class="btn btn-secondary" style="font-size: 0.75rem;" onclick="ChatModule.openWithPrompt('Tell me about ${svc.title.replace(/'/g, "\\'")}')">
            Ask AI 💬
          </button>
        </div>
      `;
      container.appendChild(card);
    });
  },

  renderRtoCodes(offices) {
    const tbody = document.getElementById('rto-codes-table-body');
    if (!tbody) return;
    tbody.innerHTML = '';

    if (!offices || offices.length === 0) {
      tbody.innerHTML = '<tr><td colspan="5" style="text-align: center; color: var(--text-muted);">No matching RTO codes found.</td></tr>';
      return;
    }

    offices.forEach(rto => {
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td><span class="badge badge-primary">${rto.rto_code}</span></td>
        <td><strong>${rto.district_name}</strong></td>
        <td>${rto.office_name}</td>
        <td><span class="badge badge-info">${rto.zone || 'Telangana'}</span></td>
        <td><a href="tel:${rto.helpline}" style="color: var(--primary); text-decoration: none; font-weight: 600;">📞 ${rto.helpline}</a></td>
      `;
      tbody.appendChild(tr);
    });
  },

  filterRtoCodes(query) {
    const q = query.toLowerCase().trim();
    const filtered = this.rtoOffices.filter(r =>
      r.rto_code.toLowerCase().includes(q) ||
      r.district_name.toLowerCase().includes(q) ||
      r.office_name.toLowerCase().includes(q) ||
      (r.zone && r.zone.toLowerCase().includes(q))
    );
    this.renderRtoCodes(filtered);
  },

  renderDepartments(items) {
    const container = document.getElementById('departments-grid');
    if (!container) return;
    container.innerHTML = '';

    items.forEach(dept => {
      const card = document.createElement('div');
      card.className = 'service-card';
      card.innerHTML = `
        <div>
          <div class="service-card-header">
            <span class="service-dept-tag">${dept.code}</span>
            <span class="badge badge-success">Active</span>
          </div>
          <h3>${dept.name}</h3>
          <p>${dept.category} — Official state public service department.</p>
          <div class="service-contact-info">
            <div>📞 Toll-Free: <strong>${dept.toll_free_number}</strong></div>
            <div>📍 ${dept.head_office_address}</div>
          </div>
        </div>
        <div style="display: flex; gap: 0.5rem; margin-top: 0.5rem;">
          <a href="${dept.official_portal}" target="_blank" class="btn btn-primary" style="flex-grow: 1; font-size: 0.75rem;">
            Visit Portal ↗
          </a>
          <button class="btn btn-secondary" style="font-size: 0.75rem;" onclick="ChatModule.openWithPrompt('Tell me about services offered by ${dept.code}')">
            Ask AI 💬
          </button>
        </div>
      `;
      container.appendChild(card);
    });
  },

  showToast(message, type = 'info') {
    const container = document.getElementById('toast-container');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = `toast ${type === 'error' ? 'toast-error' : ''}`;
    const icon = type === 'error' ? '⚠️' : '✅';
    toast.textContent = icon + ' ' + message;
    container.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = '0';
      setTimeout(() => toast.remove(), 300);
    }, 4000);
  }
};

window.addEventListener('DOMContentLoaded', () => HYBO.init());
