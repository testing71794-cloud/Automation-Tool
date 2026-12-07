import * as React from 'react'
import { Slot } from '@radix-ui/react-slot'
import { cva, type VariantProps } from 'class-variance-authority'
import { cn } from '@/lib/utils'

const buttonVariants = cva(
  'inline-flex items-center justify-center gap-2 rounded-lg text-sm font-medium transition-colors cursor-pointer disabled:pointer-events-none disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40',
  {
    variants: {
      variant: {
        default: 'bg-accent text-white shadow-xs hover:bg-blue-700',
        primary: 'bg-navy-900 text-white shadow-xs hover:bg-navy-800 dark:bg-accent dark:hover:bg-blue-600',
        secondary:
          'bg-surface text-navy-900 border border-border shadow-2xs hover:bg-slate-50 dark:text-slate-100 dark:hover:bg-slate-800/80',
        accent: 'bg-accent text-white shadow-xs hover:bg-blue-700',
        ghost: 'hover:bg-slate-100 dark:hover:bg-slate-800/70 text-navy-900 dark:text-slate-200',
        danger: 'bg-fail text-white shadow-xs hover:bg-red-700',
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
