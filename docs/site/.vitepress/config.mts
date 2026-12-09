import { defineConfig } from 'vitepress'
import { withMermaid } from 'vitepress-plugin-mermaid'

const BASE = '/comfyui_mcp/'

const creatorSidebar = [
  {
    text: 'For creators',
    items: [
      { text: 'Set up with your AI agent', link: '/getting-started-with-an-agent' },
      { text: 'Your first session', link: '/getting-started-first-session' },
      { text: 'Generate images', link: '/guides-generate' },
      { text: 'Edit images', link: '/guides-edit' },
      { text: 'Batch generation', link: '/guides-batch' },
      { text: 'Video & audio outputs', link: '/guides-media' },
      { text: 'Custom workflows', link: '/guides-custom-workflows' },
      { text: 'Manage models', link: '/guides-manage-models' },
      { text: 'Skills', link: '/reference-skills' }
    ]
  },
  {
    text: 'Switch track',
    items: [
      { text: 'For developers', link: '/for-developers' },
      { text: 'Why this server', link: '/why-this-server' },
      { text: 'Reference', link: '/reference' }
    ]
  }
]

const developerSidebar = [
  {
    text: 'For developers',
    items: [
      { text: 'Developer quickstart', link: '/getting-started' },
      { text: 'Install the server', link: '/getting-started-install' },
      { text: 'Configure', link: '/getting-started-configure' },
      { text: 'Add to your MCP client', link: '/getting-started-clients' },
      {
        text: 'Security',
        collapsed: false,
        items: [
          { text: 'The security model', link: '/security-model' },
          { text: 'Audit mode', link: '/security-audit-mode' },
          { text: 'Enforce mode & approvals', link: '/security-enforce-mode' },
          { text: 'The audit log', link: '/security-audit-log' },
          { text: 'Threat model', link: '/security-threat-model' },
          { text: 'Blocked endpoints', link: '/security-blocked-endpoints' }
        ]
      },
      {
        text: 'Architecture',
        collapsed: true,
        items: [
          { text: 'Overview', link: '/architecture/' },
          { text: 'Server & middleware', link: '/architecture/server' },
          { text: 'Client & transport', link: '/architecture/client' },
          { text: 'Workflow pipeline', link: '/architecture/workflow-pipeline' },
          { text: 'Resources & prompts', link: '/architecture/resources-prompts' },
          { text: 'Background tasks', link: '/architecture/tasks' }
        ]
      },
      {
        text: 'Operate',
        collapsed: false,
        items: [
          { text: 'Which interface?', link: '/guides-which-tool' },
          { text: 'Run securely in production', link: '/guides-production' },
          { text: 'Docker deployment', link: '/guides-docker' }
        ]
      }
    ]
  },
  {
    text: 'Reference',
    items: [
      { text: 'Overview', link: '/reference' },
      { text: 'Tools', link: '/reference-tools' },
      { text: 'Resources & prompts', link: '/reference-resources-prompts' },
      { text: 'Configuration', link: '/reference-config' },
      { text: 'Environment variables', link: '/reference-env-vars' },
      { text: 'Server capability flags', link: '/reference-server-features' },
      { text: 'Errors & recovery', link: '/reference-errors' },
      { text: 'Changelog', link: '/changelog' }
    ]
  },
  {
    text: 'Switch track',
    items: [
      { text: 'For creators', link: '/for-creators' },
      { text: 'Why this server', link: '/why-this-server' }
    ]
  }
]

const sharedSidebar = [
  {
    text: 'Choose your path',
    items: [
      { text: 'Docs home', link: '/' },
      { text: 'For creators', link: '/for-creators' },
      { text: 'For developers', link: '/for-developers' },
      { text: 'Why this server', link: '/why-this-server' },
      { text: 'How it compares', link: '/comparison' },
      { text: 'Core concepts', link: '/concepts' }
    ]
  },
  {
    text: 'Guides & reference',
    items: [
      { text: 'All guides', link: '/guides' },
      { text: 'Reference', link: '/reference' },
      { text: 'Changelog', link: '/changelog' }
    ]
  }
]

const sidebars = {
  '/for-creators': creatorSidebar,
  '/getting-started-with-an-agent': creatorSidebar,
  '/getting-started-first-session': creatorSidebar,
  '/guides-generate': creatorSidebar,
  '/guides-edit': creatorSidebar,
  '/guides-batch': creatorSidebar,
  '/guides-media': creatorSidebar,
  '/guides-custom-workflows': creatorSidebar,
  '/guides-manage-models': creatorSidebar,
  '/reference-skills': creatorSidebar,
  '/for-developers': developerSidebar,
  '/getting-started': developerSidebar,
  '/security-': developerSidebar,
  '/architecture/': developerSidebar,
  '/reference-': developerSidebar,
  '/guides-which-tool': developerSidebar,
  '/guides-production': developerSidebar,
  '/guides-docker': developerSidebar,
  '/why-this-server': sharedSidebar,
  '/what-why': sharedSidebar,
  '/concepts': sharedSidebar,
  '/comparison': sharedSidebar,
  '/guides': sharedSidebar,
  '/changelog': sharedSidebar,
  '/': sharedSidebar
}

export default withMermaid(defineConfig({
  lang: 'en-US',
  title: 'comfyui-mcp-secure',
  description:
    'A secure MCP server for ComfyUI — generate images, run workflows, and manage models from any AI agent. Workflow inspection, path sanitization, rate limiting, and audit logging built in.',
  base: BASE,
  outDir: 'dist',
  ignoreDeadLinks: false,
  head: [
    ['link', { rel: 'icon', type: 'image/svg+xml', href: BASE + 'logo.svg' }],
  ],
  transformHead: ({ pageData }) => {
    const base = BASE.replace(/\/$/, '')
    const describedby = base + '/llms.txt'
    // Per-page markdown variant URL (llmstxt.org v2 page.html.md form),
    // matching the file llms-gen.mjs writes.
    const rel = (pageData.relativePath ?? 'index.md').replace(/\.md$/, '')
    const variant = base + '/' + rel + '.html.md'
    return [
      ['link', { rel: 'describedby', type: 'text/markdown', href: describedby }],
      ['link', { rel: 'alternate', type: 'text/markdown', href: variant }],
    ]
  },
  mermaid: {
    // plugin auto-switches to theme 'dark' when VitePress dark mode is active
    securityLevel: 'loose',
    startOnLoad: false,
  },
  mermaidPlugin: {
    class: 'mermaid-blocks',
  },
  themeConfig: {
    siteTitle: 'comfyui-mcp-secure',
    nav: [
      { text: 'For creators', link: '/for-creators' },
      { text: 'For developers', link: '/for-developers' },
      { text: 'Why this server', link: '/why-this-server' },
      { text: 'Reference', link: '/reference' },
      {
        text: 'LLM',
        items: [
          { text: 'llms.txt (index)', link: BASE + 'llms.txt' },
          { text: 'llms-full.txt (one doc)', link: BASE + 'llms-full.txt' }
        ]
      },
      {
        text: 'GitHub',
        link: 'https://github.com/hybridindie/comfyui_mcp'
      }
    ],
    sidebar: sidebars,
    search: {
      provider: 'local',
      options: {
        translations: {
          button: { buttonText: 'Search docs' }
        }
      }
    },
    socialLinks: [
      { icon: 'github', link: 'https://github.com/hybridindie/comfyui_mcp' }
    ],
    editLink: {
      pattern:
        'https://github.com/hybridindie/comfyui_mcp/edit/main/docs/site/:path',
      text: 'Edit this page on GitHub'
    },
    footer: {
      message: '63 tools · 7 resources · 4 prompts',
      copyright: 'MIT Licensed. Copyright © 2026 hybridindie'
    }
  },
}))
