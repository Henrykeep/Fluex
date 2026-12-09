import {lazy, Suspense} from 'react';
import {motion} from 'framer-motion';
import {BarChart3, X} from 'lucide-react';
import {twMerge} from 'tailwind-merge';
import {popScaleVariant} from '../../lib/animations';
import {WorkspaceStateBlock} from './shared/WorkspaceStateBlock';

const AnalyticsContent=lazy(()=>import('./WorkspaceUsageAnalytics').then(module=>({default:module.WorkspaceUsageAnalytics})));

/** Composable analytics with its own lazy chart loading boundary. */
export function WorkspaceUsageAnalytics(props) {
 return <Suspense fallback={<WorkspaceStateBlock loading title="正在读取用量统计" className="mt-0 min-h-0 py-12"/>}>
  <AnalyticsContent {...props}/>
 </Suspense>;
}

/** Shared usage surface. Hosts can supply quota content or use the token analytics view. */
export function WorkspaceUsagePage({usage,range,loading,error,onChangeRange,onClose,title='API 用量统计',icon=<BarChart3 size={20} strokeWidth={2.2}/>,closeLabel='关闭面板',className,bodyClassName,children}) {
 return <motion.section variants={popScaleVariant} initial="initial" animate="animate" exit="exit"
  className={twMerge('workspace-panel flex h-full w-full max-w-none flex-col overflow-hidden rounded-none border-0 shadow-none pointer-events-auto md:h-[min(86dvh,860px)] md:max-w-6xl md:rounded-4xl md:border md:shadow-2xl',className)} aria-label={title}>
  <header className="flex shrink-0 items-center justify-between gap-4 border-b border-line/60 px-4 py-4 md:px-6 md:py-5">
   <div className="flex min-w-0 items-center gap-3 md:gap-4">
    {icon&&<div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-accent/10 text-accent">{icon}</div>}
    <div className="min-w-0">
     <h2 className="truncate text-lg font-bold tracking-tight text-strong md:text-xl">{title}</h2>
    </div>
   </div>
   {onClose&&<button type="button" onClick={onClose} aria-label={closeLabel} className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-soft text-subtle transition-colors hover:bg-softer"><X size={18}/></button>}
  </header>
  <div className={twMerge('min-h-0 flex-1 overflow-y-auto px-4 pb-6 md:px-6',bodyClassName)}>
   {children!==undefined?children:
    <WorkspaceUsageAnalytics usage={usage} range={range} loading={loading} error={error} onChangeRange={onChangeRange}/>
   }
  </div>
 </motion.section>;
}
