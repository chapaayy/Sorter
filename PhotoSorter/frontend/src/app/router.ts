import { createRouter, createWebHistory } from 'vue-router'
export const router = createRouter({
  history: createWebHistory('/'),
  scrollBehavior(to, from, saved) { return saved ?? (to.path !== from.path ? { top: 0 } : undefined) },
  routes: [
    { path: '/', redirect: '/fo' },
    { path: '/login', name: 'login', component: () => import('../features/auth/LoginView.vue'), meta: { public: true } },
    { path: '/register', name: 'register', component: () => import('../features/auth/RegisterView.vue'), meta: { public: true } },
    { path: '/fo', name: 'fo', component: () => import('../features/fo/FoList.vue') },
    { path: '/fo/:batchId', name: 'fo-gallery', component: () => import('../features/fo/FoGallery.vue') },
    { path: '/references', name: 'references', component: () => import('../features/references/ReferenceLibrary.vue') },
    { path: '/queue', name: 'queue', component: () => import('../features/queue/QueueView.vue') },
    { path: '/queue/runs/:runId', name: 'run-detail', component: () => import('../features/queue/RunDetail.vue') },
    { path: '/results', name: 'results', component: () => import('../features/results/ResultsList.vue'), meta:{viewer:true} },
    { path: '/results/:runId', name: 'result-detail', component: () => import('../features/results/ResultDetail.vue'), meta:{viewer:true} },
    { path: '/tools', name: 'tools', component: () => import('../features/tools/ToolsHome.vue') },
    { path: '/tools/conversion', name: 'tool-conversion', component: () => import('../features/tools/ConversionView.vue') },
    { path: '/tools/conversion/:jobId', name: 'tool-detail', component: () => import('../features/tools/ToolDetailView.vue') },
    { path: '/logs', name: 'logs', component: () => import('../features/logs/LogsView.vue') },
    { path: '/admin', name: 'admin', component: () => import('../features/admin/AdminView.vue') },
    { path: '/profile', name: 'profile', component: () => import('../features/settings/PersonalAccount.vue'), meta:{viewer:true} },
    { path: '/settings', name: 'settings', component: () => import('../features/settings/SettingsView.vue') },
    { path: '/:pathMatch(.*)*', redirect: '/fo' }
  ]
})
