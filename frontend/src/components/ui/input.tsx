import * as React from 'react'
import { cn } from '@/lib/utils'

export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  ({ className, ...props }, ref) => (
    <input
      ref={ref}
      className={cn(
        'flex h-9 w-full rounded-[10px] border border-border bg-surface px-3 py-2 text-sm text-navy-950 dark:text-slate-100 placeholder:text-muted/80 shadow-[0_1px_2px_rgba(16,24,40,0.04)] transition-colors outline-none focus:border-accent focus:ring-2 focus:ring-accent/20 disabled:opacity-50',
        className,
      )}
      {...props}
    />
  ),
)
Input.displayName = 'Input'
