import { Link } from 'react-router-dom'

export function Button({
  children,
  to,
  type = 'button',
  variant = 'primary',
  size = 'md',
  icon: Icon,
  iconPosition = 'left',
  disabled = false,
  onClick,
  className = '',
  'aria-label': ariaLabel,
  ...props
}) {
  const baseStyles =
    'inline-flex items-center justify-center font-bold rounded-full transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-primary-600 disabled:opacity-50 disabled:pointer-events-none cursor-pointer select-none'

  const sizeStyles = {
    sm: 'text-[12px] px-3 py-1.5 gap-1.5',
    md: 'text-[13px] px-4 py-2 gap-2',
    lg: 'text-[14px] px-5 py-2.5 gap-2.5',
  }

  const variantStyles = {
    primary:
      'bg-primary-600 hover:bg-primary-400 text-white border border-transparent focus-visible:ring-primary-600',
    secondary:
      'bg-white text-primary-600 hover:text-primary-400 border border-primary-600 hover:border-primary-400 focus-visible:ring-primary-400',
    outline:
      'bg-white text-primary-600 hover:text-primary-400 border border-primary-600 hover:border-primary-400 focus-visible:ring-primary-400',
    subtle:
      'bg-slate-100 hover:bg-slate-200 text-slate-700 border border-slate-200 focus-visible:ring-slate-400',
    ghost:
      'bg-transparent hover:bg-slate-100 text-primary-600 hover:text-primary-400 focus-visible:ring-primary-400',
  }

  const classes = `${baseStyles} ${sizeStyles[size] || sizeStyles.md} ${
    variantStyles[variant] || variantStyles.primary
  } ${className}`

  const iconElement = Icon ? (
    <Icon
      className={size === 'sm' ? 'w-3.5 h-3.5' : size === 'lg' ? 'w-5 h-5' : 'w-4 h-4'}
      aria-hidden="true"
    />
  ) : null

  // Prevent duplicate '+' if an icon is already provided and label starts with '+'
  const cleanChildren =
    Icon && typeof children === 'string' && children.trimStart().startsWith('+')
      ? children.replace(/^\s*\+\s*/, '')
      : children

  const content = (
    <>
      {Icon && iconPosition === 'left' && iconElement}
      <span>{cleanChildren}</span>
      {Icon && iconPosition === 'right' && iconElement}
    </>
  )

  if (to) {
    return (
      <Link to={to} className={classes} aria-label={ariaLabel} {...props}>
        {content}
      </Link>
    )
  }

  return (
    <button
      type={type}
      className={classes}
      disabled={disabled}
      onClick={onClick}
      aria-label={ariaLabel}
      {...props}
    >
      {content}
    </button>
  )
}

export default Button
