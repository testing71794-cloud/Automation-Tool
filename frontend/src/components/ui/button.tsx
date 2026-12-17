import * as React from 'react'
import { Slot } from '@radix-ui/react-slot'
import { cva, type VariantProps } from 'class-variance-authority'
import { cn } from '@/lib/utils'

const buttonVariants = cva(
  'inline-flex items-center justify-center gap-2 rounded-[10px] text-sm font-semibold transition-all cursor-pointer disabled:pointer-events-none disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/35 focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--color-bg)]',
  {
    variants: {
      variant: {
        default:
          'bg-accent text-white shadow-[0_1px_2px_rgba(16,24,40,0.06)] hover:bg-accent-hover hover:shadow-[0_4px_12px_rgba(45,91,255,0.28)]',
        primary:
          'bg-navy-800 text-white shadow-[0_1px_2px_rgba(16,24,40,0.06)] hover:bg-navy-700 dark:bg-accent dark:hover:bg-accent-hover',
        secondary:
          'bg-surface text-navy-900 border border-border shadow-[0_1px_2px_rgba(16,24,40,0.04)] hover:bg-slate-50 hover:border-slate-300 dark:text-slate-100 dark:hover:bg-slate-800/80 dark:hover:border-slate-600',
        accent:
          'bg-accent text-white shadow-[0_1px_2px_rgba(16,24,40,0.06)] hover:bg-accent-hover hover:shadow-[0_4px_12px_rgba(45,91,255,0.28)]',
        ghost: 'hover:bg-slate-100 dark:hover:bg-slate-800/70 text-navy-900 dark:text-slate-200 font-medium',
        danger: 'bg-fail text-white shadow-[0_1px_2px_rgba(16,24,40,0.06)] hover:bg-red-700',
      },
      size: {
        default: 'h-9 px-4 py-2',
        sm: 'h-8 px-3 text-xs',
        lg: 'h-11 px-6 text-sm font-semibold',
        icon: 'h-9 w-9',
      },
    },
    defaultVariants: { variant: 'default', size: 'default' },
  },
)

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : 'button'
    return <Comp className={cn(buttonVariants({ variant, size, className }))} ref={ref} {...props} />
  },
)
Button.displayName = 'Button'
