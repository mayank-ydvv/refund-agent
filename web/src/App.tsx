import { AdminPage } from './admin/AdminPage'
import { CustomerPage } from './CustomerPage'

export default function App() {
  const admin = window.location.pathname.startsWith('/admin')
  return (
    <div className="min-h-screen bg-slate-50">
      <header className="border-b border-slate-200 bg-white">
        <div className={`mx-auto flex items-center justify-between px-6 py-4 ${admin ? 'max-w-6xl' : 'max-w-xl'}`}>
          <a href="/" className="font-semibold text-slate-900">Returns &amp; Refunds</a>
          <a href={admin ? '/' : '/admin'} className="text-sm text-slate-500 hover:text-slate-900">
            {admin ? 'Customer page' : 'Admin'}
          </a>
        </div>
      </header>
      <main className={`mx-auto px-6 py-10 ${admin ? 'max-w-6xl' : 'max-w-xl'}`}>
        {admin ? <AdminPage /> : <CustomerPage />}
      </main>
    </div>
  )
}
