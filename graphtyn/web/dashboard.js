import {
  setView, setDim, setMemoryGraphMode, toggleRotate, toggleVertexBlink, updateLinkStyles,
  refreshMemoryColorControls, selectMemoryColorKind, selectMemoryPalette, changeMemoryColor, toggleMemoryHaloLink,
  toggleRadiance, resetMemoryColorType, resetMemoryColorSettings, focusNode, applyFilter, renderCommunityNodes, changeGraphStyle, changeNodeColor, changeNodeShape, changePalette,
  changeStyleColors, closeBlastPanel, doReindex, exportGraphData, exportGraphPNG, setPRBase,
  onFolderPicked, selectProject, toggleAllComm, toggleComm, toggleDD, toggleGitignore,
  toggleLeftSidebar, toggleOrganic3d, toggleRightSidebar, loadHistoryUI, toggleNodeDesc,
  openRegister, closeRegister, selMode, submitRegister, openTutorial, closeTutorial,
  loadProjects, loadBrains, selectBrain, loadAgents, selectAgent, startLegacyConsolidation,
  openBrainRegister, closeBrainRegister, submitBrainRegister,
  openAgentRegister, closeAgentRegister, submitAgentRegister,
  updateModelEstimate, initWatchPolling, openQualityPanel, closeQualityPanel,
  addNodeToContext, removeNodeFromContext, clearContextSelection, generateContextBundle,
  copyContextBundle, focusWebFlow, clearWebFlow, loadIndexUpdate, loadAmbiguities,
  reviewAmbiguity, validateAgentAnswer, generateChangeReport, openMemoryPanel,
  closeMemoryPanel, loadMemoryOverview, searchSharedMemory, correctSharedMemory, forgetSharedMemory,
  showSharedMemoryGraph, openSessionDetail, focusMemoryNode, focusMemorySession, clearMemorySessionFocus,
  loadMoreMemoryTopics, searchMemorySessions, loadMoreMemorySessions, linkAgentProfile,
  discoverHistoricalMemory, applyHistoricalMemory, copyNodeReference, syncMemorySpace,
  syncAllMemorySpaces, retryMemoryEnrichment, toggleMemoryWatch, changeMemoryWatchInterval, verifyProjectMcp,
  loadOpenClawPanel, syncOpenClaw, openOpenClawBrain
} from './js/__handlers.js';
import { state } from './js/state.js';
import { initServiceStatus } from './js/service.js';
import { refreshLegends, dismissViewHint } from './js/legend.js';
import { toggleActivityPanel, selectActivityQuery, focusActivityQuery, resetActivityFocus, setActivityFollow, setActivityLogging } from './js/activity.js';
import { loadWorkInProgress } from './js/work.js';
import { fitGraph } from './js/framing.js';
import { openHelp, closeHelp, toggleAnonymous, startDemo, handleShortcut } from './js/help.js';

// ── Helpers ───────────────────────────────────────────────────────────────



    // ── Dropdown ──────────────────────────────────────────────────────────────


    function closeDropdownMenus() {
      document.querySelectorAll('.dd-wrap').forEach(d => {
        d.classList.remove('open');
        const button = d.querySelector(':scope > button');
        if (button) button.setAttribute('aria-expanded', 'false');
      });
      document.body.classList.remove('header-menu-open');
    }
    document.addEventListener('click', e => {
      if (!e.target.closest('.dd-wrap')) closeDropdownMenus();
    });
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape') {
        closeDropdownMenus();
        closeQualityPanel();
        closeMemoryPanel();
        closeRegister();
        closeBrainRegister();
        closeTutorial();
        closeBlastPanel();
        closeHelp();
      } else if (handleShortcut(e)) {
        e.preventDefault();
      }
    });

    // ── Modals ────────────────────────────────────────────────────────────────



    // ── Projects ──────────────────────────────────────────────────────────────



    // ── View / Dim ────────────────────────────────────────────────────────────












    // ── Communities sidebar ───────────────────────────────────────────────────



    // ── Filter ────────────────────────────────────────────────────────────────



    // ── Graph render ──────────────────────────────────────────────────────────



    
    // ── Blast Radius & Interactive Node Inspector ───────────────────────────
    state.selectedNode = null;




    state.descExpanded = false;



    
// ── Boot ──────────────────────────────────────────────────────────────────
    const WELCOME_KEY = 'graphtyn.welcome.0.6.1';
    function showWelcomeOnce() {
      try {
        if (localStorage.getItem(WELCOME_KEY)) return;
      } catch (_) { /* El dashboard sigue funcionando si el almacenamiento está bloqueado. */ }
      const url = document.getElementById('welcome-dashboard-url');
      if (url) url.textContent = window.location.origin;
      document.getElementById('modal-welcome')?.classList.add('show');
    }
    function closeWelcome() {
      document.getElementById('modal-welcome')?.classList.remove('show');
      try { localStorage.setItem(WELCOME_KEY, 'seen'); } catch (_) {}
    }

    let booted = false;
    function boot() {
      if (booted) return;
      booted = true;
      refreshMemoryColorControls();
      showWelcomeOnce();
      loadProjects(true);
      initWatchPolling();
      initServiceStatus();
      refreshLegends();
    }
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', boot);
    } else {
      boot();
    }




function openFromChanges(nodeId) {
  setView('code');
  setTimeout(() => focusNode(nodeId), 500);
}

Object.assign(window, {applyFilter, renderCommunityNodes, changeGraphStyle, changeNodeColor, changeNodeShape, changePalette, changeStyleColors, refreshMemoryColorControls, selectMemoryColorKind, selectMemoryPalette, changeMemoryColor, toggleMemoryHaloLink, toggleRadiance, resetMemoryColorType, resetMemoryColorSettings, closeBlastPanel, closeRegister, closeBrainRegister, closeAgentRegister, closeTutorial, closeWelcome, doReindex, exportGraphData, exportGraphPNG, onFolderPicked, openRegister, openBrainRegister, openAgentRegister, openTutorial, selMode, setDim, setView, setMemoryGraphMode, setPRBase, submitRegister, submitBrainRegister, submitAgentRegister, toggleAllComm, toggleComm, toggleDD, toggleGitignore, toggleLeftSidebar, toggleOrganic3d, toggleRightSidebar, toggleRotate, toggleVertexBlink, updateLinkStyles, focusNode, focusWebFlow, clearWebFlow, copyNodeReference, openFromChanges, selectProject, selectBrain, loadBrains, loadAgents, selectAgent, startLegacyConsolidation, loadHistoryUI, toggleNodeDesc, updateModelEstimate, openQualityPanel, closeQualityPanel, addNodeToContext, removeNodeFromContext, clearContextSelection, generateContextBundle, copyContextBundle, loadIndexUpdate, loadAmbiguities, reviewAmbiguity, validateAgentAnswer, generateChangeReport, openMemoryPanel, closeMemoryPanel, loadMemoryOverview, searchSharedMemory, searchMemorySessions, loadMoreMemorySessions, loadMoreMemoryTopics, correctSharedMemory, forgetSharedMemory, showSharedMemoryGraph, openSessionDetail, focusMemoryNode, focusMemorySession, clearMemorySessionFocus, linkAgentProfile, discoverHistoricalMemory, applyHistoricalMemory, syncMemorySpace, syncAllMemorySpaces, retryMemoryEnrichment, toggleMemoryWatch, changeMemoryWatchInterval, loadOpenClawPanel, syncOpenClaw, openOpenClawBrain});
Object.assign(window, {verifyProjectMcp, dismissViewHint, openHelp, closeHelp, toggleAnonymous, startDemo, toggleActivityPanel, selectActivityQuery, focusActivityQuery, resetActivityFocus, setActivityFollow, setActivityLogging, loadWorkInProgress, fitGraph});
