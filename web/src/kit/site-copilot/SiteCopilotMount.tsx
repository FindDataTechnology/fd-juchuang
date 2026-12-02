// 宿主胶水：发布包 SiteCopilot 不读 Vite env / router，这里只负责注入。
import { SiteCopilot as KitSiteCopilot } from '@finddatatechnology/chat-kit'
import type { SiteCopilotProps as KitSiteCopilotProps } from '@finddatatechnology/chat-kit'
import { useLocation, useNavigate } from 'react-router-dom'

type Props = Pick<KitSiteCopilotProps, 'line' | 'lineName' | 'navTargets'>

export function SiteCopilotMount({ line, lineName, navTargets }: Props) {
  const navigate = useNavigate()
  const location = useLocation()
  const env = (import.meta as unknown as { env?: Record<string, string> }).env ?? {}
  return (
    <KitSiteCopilot
      line={line}
      lineName={lineName}
      navTargets={navTargets}
      origin={String(env.VITE_WANXING_ORIGIN ?? '').trim() || 'https://wanxing.finddatatech.cloud'}
      enabled={String(env.VITE_COPILOT_MOUNT ?? '').toLowerCase() !== 'off'}
      navigate={navigate}
      location={location}
    />
  )
}
