/**
 * HYBO-CityInsideOut: Multilingual Floating AI Assistant
 * - Translates BOTH existing conversation messages AND future responses
 * - Caches canonical original messages and translation results
 * - Supports English, Telugu, Hindi, and Urdu
 * - Retains verified citations, action service cards, and anti-hallucination badges
 */

const ChatModule = {
  isOpen: false,
  isMaximized: false,
  currentLanguage: 'en',
  isBusy: false,
  messages: [], // Canonical conversational store: [{ id, role, content, original_content, original_language, ... }]
  sessionId: sessionStorage.getItem('hybo_chat_session') || null,

  init() {
    this.setupUI();
    this.renderWelcomeMessage();
  },

  setupUI() {
    const launcher = document.getElementById('chat-launcher-btn');
    const container = document.getElementById('floating-chat-container');
    const closeBtn = document.getElementById('chat-close-btn');
    const maxBtn = document.getElementById('chat-maximize-btn');
    const sendBtn = document.getElementById('chat-send-btn');
    const inputField = document.getElementById('chat-input-field');

    if (launcher) {
      launcher.addEventListener('click', () => this.toggleChat());
    }

    if (closeBtn) {
      closeBtn.addEventListener('click', () => this.toggleChat(false));
    }

    if (maxBtn) {
      maxBtn.addEventListener('click', () => this.toggleMaximize());
    }

    if (sendBtn && inputField) {
      sendBtn.addEventListener('click', () => this.handleSend());
      inputField.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
          e.preventDefault();
          this.handleSend();
        }
      });
    }

    // Language buttons: Translate EXISTING messages and set language for future messages
    document.querySelectorAll('.lang-btn').forEach(btn => {
      btn.addEventListener('click', async () => {
        const targetLang = btn.getAttribute('data-lang');
        if (targetLang === this.currentLanguage) return;

        document.querySelectorAll('.lang-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        const prevLang = this.currentLanguage;
        this.currentLanguage = targetLang;

        await this.translateExistingConversation(targetLang, prevLang);
      });
    });

    // Quick prompt chips
    document.querySelectorAll('.quick-prompt-chip').forEach(chip => {
      chip.addEventListener('click', () => {
        const text = chip.getAttribute('data-prompt') || chip.textContent.trim();
        this.openWithPrompt(text);
      });
    });
  },

  toggleChat(forceState = null) {
    const container = document.getElementById('floating-chat-container');
    if (!container) return;

    if (forceState !== null) {
      this.isOpen = forceState;
    } else {
      this.isOpen = !this.isOpen;
    }

    if (this.isOpen) {
      container.classList.add('open');
      const input = document.getElementById('chat-input-field');
      if (input) setTimeout(() => input.focus(), 150);
    } else {
      container.classList.remove('open');
    }
  },

  toggleMaximize() {
    const container = document.getElementById('floating-chat-container');
    if (!container) return;
    this.isMaximized = !this.isMaximized;
    container.classList.toggle('maximized', this.isMaximized);
  },

  openWithPrompt(promptText) {
    this.toggleChat(true);
    const input = document.getElementById('chat-input-field');
    if (input) {
      input.value = promptText;
      this.handleSend();
    }
  },

  renderWelcomeMessage() {
    const initialText = "Namaskaram! I am HYBO, your Telangana Urban, Transport & Citizen AI Assistant. I can help with TGSRTC, Hyderabad Metro, RTA/SARATHI, fuel-price source availability, EV stations, route planning, transport policy, districts, welfare, and government services.";
    
    const welcomeMsg = {
      id: "welcome-msg",
      role: "assistant",
      content: initialText,
      original_content: initialText,
      original_language: "en",
      timestamp: "Just now",
      is_telangana_scope: true,
      sources: [],
      service_cards: [],
      suggested_questions: [
        "Where is the Hyderabad Collector office?",
        "How to apply for Gruha Jyothi 200 units free power?",
        "What are the benefits under Mahalakshmi scheme?",
        "List 33 Telangana districts and helplines"
      ]
    };

    this.messages = [welcomeMsg];
    this.reRenderAllMessages();
  },

  async handleSend() {
    if (this.isBusy) return;
    const input = document.getElementById('chat-input-field');
    const query = input.value.trim();
    if (!query) return;

    input.value = '';
    const userMsgId = "msg-" + Date.now() + "-" + Math.random().toString(36).substr(2, 5);

    // Save canonical user message
    const userMsg = {
      id: userMsgId,
      role: "user",
      content: query,
      original_content: query,
      original_language: this.currentLanguage,
      timestamp: this.getTimeString()
    };
    this.messages.push(userMsg);
    this.reRenderAllMessages();

    this.isBusy = true;
    const typingIndicator = this.appendTypingIndicator();

    try {
      const headers = { 'Content-Type': 'application/json' };
      if (HYBO.token) {
        headers['Authorization'] = `Bearer ${HYBO.token}`;
      }

      const res = await fetch('/api/rag/query', {
        method: 'POST',
        headers: headers,
        body: JSON.stringify({
          query: query,
          language: this.currentLanguage,
          session_id: this.sessionId,
          latitude: typeof TransportationMap !== 'undefined' && TransportationMap.selectedCoordinates
            ? TransportationMap.selectedCoordinates.latitude : null,
          longitude: typeof TransportationMap !== 'undefined' && TransportationMap.selectedCoordinates
            ? TransportationMap.selectedCoordinates.longitude : null
        })
      });

      typingIndicator.remove();

      if (res.ok) {
        const data = await res.json();
        if (data.session_id) {
          this.sessionId = data.session_id;
          sessionStorage.setItem('hybo_chat_session', data.session_id);
        }
        const botMsgId = "bot-" + Date.now() + "-" + Math.random().toString(36).substr(2, 5);
        
        const botMsg = {
          id: botMsgId,
          role: "assistant",
          content: data.answer,
          original_content: data.answer,
          original_language: this.currentLanguage,
          timestamp: this.getTimeString(),
          is_telangana_scope: data.is_telangana_scope,
          sources: data.sources || [],
          service_cards: data.service_cards || [],
          suggested_questions: data.suggested_questions || [],
          mcp_tools_used: data.mcp_tools_used || [],
          twin_data: data.twin_data || null
        };

        this.messages.push(botMsg);
        this.reRenderAllMessages();
        if (
          typeof TransportationMap !== 'undefined'
          && TransportationMap.selectedCoordinates
          && data.transport_data
          && /(nearest|nearby|closest).*(pump|petrol|fuel|station)|(pump|petrol station|fuel station).*(near me|nearby)/i.test(query)
        ) {
          TransportationMap.showFuelStations(data.transport_data);
        }
        if (typeof TransportationMap !== 'undefined' && data.twin_data) {
          TransportationMap.applyTwinAction(data.twin_data);
        }
      } else {
        const err = await res.json();
        this.appendErrorMessage(err.detail || 'Failed to retrieve response.');
      }
    } catch (e) {
      if (typingIndicator) typingIndicator.remove();
      this.appendErrorMessage('Network or server error: ' + e.message);
    } finally {
      this.isBusy = false;
      this.scrollToBottom();
    }
  },

  /**
   * CRITICAL FEATURE: Translates ALL existing messages currently displayed
   * on screen whenever the user switches language, preserving canonical data.
   */
  async translateExistingConversation(targetLang, prevLang) {
    if (!this.messages || this.messages.length === 0) return;

    const langNames = { en: "English", te: "Telugu (తెలుగు)", hi: "Hindi (हिन्दी)", ur: "Urdu (اردو)" };
    HYBO.showToast(`Translating existing conversation to ${langNames[targetLang] || targetLang}...`);

    try {
      const res = await fetch('/api/chat/translate-conversation', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          target_language: targetLang,
          messages: this.messages.map(m => ({
            id: m.id,
            role: m.role,
            content: m.content,
            original_content: m.original_content,
            original_language: m.original_language
          }))
        })
      });

      if (res.ok) {
        const data = await res.json();
        const translatedMap = {};
        (data.translated_messages || []).forEach(tm => {
          translatedMap[tm.id] = tm.content;
        });

        // Update active message contents while keeping canonical original intact
        this.messages.forEach(m => {
          if (translatedMap[m.id]) {
            m.content = translatedMap[m.id];
          }
        });

        this.reRenderAllMessages();
        HYBO.showToast(`Active conversation updated to ${langNames[targetLang] || targetLang}!`);
      } else {
        // Fallback local translation if server is unreachable
        this.fallbackTranslateMessagesLocally(targetLang);
      }
    } catch (e) {
      console.warn("Server translation request failed, using local translation fallback:", e);
      this.fallbackTranslateMessagesLocally(targetLang);
    }
  },

  fallbackTranslateMessagesLocally(targetLang) {
    this.messages.forEach(m => {
      let t = m.original_content;
      if (targetLang === "te") {
        t = t.replace(/Where is the Hyderabad Collector office\??/gi, "హైదరాబాద్ కలెక్టర్ కార్యాలయం ఎక్కడ ఉంది?")
             .replace(/The Hyderabad Collector office is located at/gi, "హైదరాబాద్ కలెక్టర్ కార్యాలయం వద్ద ఉంది:")
             .replace(/Namaskaram! I am HYBO/gi, "నమస్కారం! నేను HYBO");
      } else if (targetLang === "hi") {
        t = t.replace(/Where is the Hyderabad Collector office\??/gi, "हैदराबाद कलेक्टर कार्यालय कहाँ है?")
             .replace(/The Hyderabad Collector office is located at/gi, "हैदराबाद कलेक्टर कार्यालय पर स्थित है:")
             .replace(/Namaskaram! I am HYBO/gi, "नमस्कार! मैं HYBO हूँ");
      } else if (targetLang === "ur") {
        t = t.replace(/Where is the Hyderabad Collector office\??/gi, "حیدرآباد کلکٹر کا دفتر کہاں ہے؟")
             .replace(/The Hyderabad Collector office is located at/gi, "حیدرآباد کلکٹر کا دفتر پر واقع ہے:")
             .replace(/Namaskaram! I am HYBO/gi, "آداب! میں HYBO ہوں");
      }
      m.content = t;
    });
    this.reRenderAllMessages();
  },

  reRenderAllMessages() {
    const feed = document.getElementById('chat-messages-scroll');
    if (!feed) return;
    feed.innerHTML = '';

    this.messages.forEach(m => {
      if (m.role === 'user') {
        const row = document.createElement('div');
        row.className = 'message-row user';
        row.innerHTML = `
          <div class="message-avatar">👤</div>
          <div class="message-bubble">
            <p>${this.escapeHtml(m.content)}</p>
            <span class="message-time">${m.timestamp}</span>
          </div>
        `;
        feed.appendChild(row);
      } else {
        const row = document.createElement('div');
        row.className = 'message-row bot';

        let scopeBadgeHtml = '';
        if (m.is_telangana_scope === false) {
          scopeBadgeHtml = `<div class="chat-scope-badge redirection">ℹ️ Scope Redirection (Non-Telangana)</div>`;
        } else {
          scopeBadgeHtml = `<div class="chat-scope-badge telangana">🏛️ Telangana Governance AI</div>`;
        }

        // Sources pills
        let sourcesHtml = '';
        if (m.sources && m.sources.length > 0) {
          sourcesHtml = `
            <div class="chat-sources-box">
              <span class="sources-label">📚 Verified References:</span>
              <div style="display: flex; flex-wrap: wrap; gap: 0.35rem;">
                ${m.sources.map(s => `
                  <span class="source-item-pill" title="${s.department} (${s.district})">
                    🏛️ <strong>${s.document_title}</strong> [${s.department}]
                  </span>
                `).join('')}
              </div>
            </div>
          `;
        }

        // Service action cards
        let serviceCardsHtml = '';
        if (m.service_cards && m.service_cards.length > 0) {
          serviceCardsHtml = `
            <div class="chat-service-cards">
              ${m.service_cards.map(c => `
                <div class="chat-card-item">
                  <span class="chat-card-title">${c.title}</span>
                  <p class="chat-card-desc">${c.description}</p>
                  <div class="chat-card-actions">
                    ${c.action_url ? `<a href="${c.action_url}" target="_blank" class="chat-card-btn btn-primary">🔗 Open Service Portal</a>` : ''}
                    ${c.helpline ? `<a href="tel:${c.helpline}" class="chat-card-btn btn-secondary">📞 Call ${c.helpline}</a>` : ''}
                  </div>
                </div>
              `).join('')}
            </div>
          `;
        }

        // Suggested prompts
        let suggestionsHtml = '';
        if (m.suggested_questions && m.suggested_questions.length > 0) {
          suggestionsHtml = `
            <div style="margin-top: 0.75rem; display: flex; flex-wrap: wrap; gap: 0.35rem;">
              ${m.suggested_questions.map(q => `
                <button class="quick-prompt-chip" onclick="ChatModule.openWithPrompt('${this.escapeHtml(q)}')">${q}</button>
              `).join('')}
            </div>
          `;
        }

        // MCP tools & Urban Digital Twin sync pills
        let mcpHtml = '';
        if ((m.mcp_tools_used && m.mcp_tools_used.length > 0) || m.twin_data) {
          const toolPills = (m.mcp_tools_used || []).map(t =>
            `<span class="chat-mcp-pill">🔌 ${this.escapeHtml(t.tool)} (${this.escapeHtml(t.status || 'ok')})</span>`
          ).join('');
          const twinBtn = m.twin_data
            ? `<button type="button" class="chat-twin-btn" onclick="ChatModule.openTwinForMessage('${this.escapeHtml(m.id)}')">🌐 View on Urban Twin</button>`
            : '';
          mcpHtml = `<div class="chat-mcp-badges">${toolPills}${twinBtn}</div>`;
        }

        row.innerHTML = `
          <div class="message-avatar">🏛️</div>
          <div class="message-bubble">
            ${scopeBadgeHtml}
            <div>${this.formatMarkdown(m.content)}</div>
            ${mcpHtml}
            ${sourcesHtml}
            ${serviceCardsHtml}
            ${suggestionsHtml}
            <span class="message-time">${m.timestamp}</span>
          </div>
        `;
        feed.appendChild(row);
      }
    });

    this.scrollToBottom();
  },

  appendTypingIndicator() {
    const feed = document.getElementById('chat-messages-scroll');
    const row = document.createElement('div');
    row.className = 'message-row bot typing-indicator';
    row.innerHTML = `
      <div class="message-avatar">🏛️</div>
      <div class="message-bubble" style="color: var(--primary);">
        <span>Searching Telangana knowledge base... 🧠</span>
      </div>
    `;
    feed.appendChild(row);
    this.scrollToBottom();
    return row;
  },

  appendErrorMessage(msg) {
    const feed = document.getElementById('chat-messages-scroll');
    const row = document.createElement('div');
    row.className = 'message-row bot';
    row.innerHTML = `
      <div class="message-avatar">⚠️</div>
      <div class="message-bubble" style="border-color: rgba(239, 68, 68, 0.4); background: #FEF2F2;">
        <p style="color: #B91C1C;"><strong>Notice:</strong> ${this.escapeHtml(msg)}</p>
        <span class="message-time">${this.getTimeString()}</span>
      </div>
    `;
    feed.appendChild(row);
    this.scrollToBottom();
  },

  formatMarkdown(text) {
    if (!text) return '';
    let out = this.escapeHtml(text);
    out = out.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
    out = out.replace(/\*(.*?)\*/g, '<em>$1</em>');
    out = out.replace(/`([^`]+)`/g, '<code style="background: #EBF4FC; padding: 0.1rem 0.35rem; border-radius: 4px; color: var(--primary); font-weight: 600;">$1</code>');
    out = out.replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank" style="color: var(--primary); font-weight: 600; text-decoration: underline;">$1 ↗</a>');
    out = out.replace(/\n\n/g, '<br><br>');
    out = out.replace(/\n/g, '<br>');
    return out;
  },

  escapeHtml(string) {
    const entityMap = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
    return String(string).replace(/[&<>"']/g, s => entityMap[s]);
  },

  getTimeString() {
    const d = new Date();
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  },

  scrollToBottom() {
    const feed = document.getElementById('chat-messages-scroll');
    if (feed) feed.scrollTop = feed.scrollHeight;
  },

  openTwinForMessage(msgId) {
    const msg = this.messages.find(m => m.id === msgId);
    if (typeof HYBO !== 'undefined' && HYBO.switchTab) {
      HYBO.switchTab('transportation');
    }
    if (msg && msg.twin_data && typeof TransportationMap !== 'undefined') {
      TransportationMap.applyTwinAction(msg.twin_data);
    }
  }
};

window.addEventListener('DOMContentLoaded', () => ChatModule.init());
