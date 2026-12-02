import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// 两个地方跟默认不一样，都是有原因的：
//
// 1. `base: '/'`（不是 './'）。页面挂在 /contact/<会话> 这种两段路径上，相对路径
//    会让浏览器去 /contact/assets/xxx.js 找脚本 —— 404，白屏。
// 2. dev 时把 /api 代理到 Python 那个服务上。前端代码里一律写相对路径 `/api/...`，
//    于是"开发时"和"构建后由 Python 发"这两种跑法行为一致，不用两套地址。
export default defineConfig({
  plugins: [react()],
  base: '/',
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // 本地页面，看的是"哪一行代码算出了这个数"，留 map 值这个体积
    sourcemap: true,
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:8763',
    },
  },
})
