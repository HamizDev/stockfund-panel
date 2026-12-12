import { lazy } from 'react'
import { FlaskConical } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

const Page = lazy(() => import('./LabPage'))
const extension: FrontendExtension = {
  id: 'research.quant_lab', apiVersion: 1,
  routes: [{ id: 'quant-lab', path: '/quant-lab', component: Page }],
  navigation: [{ id: 'quant-lab', routeId: 'quant-lab', label: '量化研究中心', icon: FlaskConical, order: 181 }],
}
export default extension
