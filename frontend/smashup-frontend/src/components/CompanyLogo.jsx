import { useEffect, useState } from 'react';

export const deriveInitials = (companyName = '') => {
  const cleaned = String(companyName)
    .replace(/[^A-Za-z0-9\s]/g, ' ')
    .trim();
  const words = cleaned.split(/\s+/).filter(Boolean);
  if (words.length === 0) return '?';
  if (words.length === 1) return words[0][0].toUpperCase();
  return `${words[0][0]}${words[1][0]}`.toUpperCase();
};

const AVATAR_PALETTES = [
  'bg-blue-600/20 text-blue-300 border-blue-500/40',
  'bg-purple-600/20 text-purple-300 border-purple-500/40',
  'bg-emerald-600/20 text-emerald-300 border-emerald-500/40',
  'bg-amber-600/20 text-amber-300 border-amber-500/40',
];

const pickPalette = (name = '') => {
  let hash = 0;
  for (let i = 0; i < name.length; i += 1) {
    hash = (hash * 31 + name.charCodeAt(i)) % AVATAR_PALETTES.length;
  }
  return AVATAR_PALETTES[Math.abs(hash) % AVATAR_PALETTES.length];
};

export const CompanyLogo = ({
  companyName,
  logoUrl,
  logoSource,
  logoInitials,
  size = 'md',
}) => {
  const [imageFailed, setImageFailed] = useState(false);
  const [imageLoaded, setImageLoaded] = useState(false);

  useEffect(() => {
    setImageFailed(false);
    setImageLoaded(false);
  }, [logoUrl]);

  const initials = logoInitials || deriveInitials(companyName);
  const hasUsableImage = Boolean(logoUrl) && logoSource !== 'GENERATED' && !imageFailed;

  const sizeClasses =
    size === 'lg'
      ? 'w-16 h-16 text-xl rounded-xl'
      : 'w-12 h-12 text-base rounded-lg';

  return (
    <div className="inline-flex flex-col items-start gap-1">
      <div
        className={`relative flex items-center justify-center shrink-0 overflow-hidden border ${sizeClasses} ${
          hasUsableImage
            ? 'bg-white border-github-border p-1.5'
            : `${pickPalette(companyName)} font-semibold tracking-wide select-none`
        }`}
        aria-label={`${companyName} logo`}
      >
        {hasUsableImage ? (
          <>
            {!imageLoaded && (
              <div className="absolute inset-0 bg-github-secondary animate-pulse" />
            )}
            <img
              src={logoUrl}
              alt={`${companyName} logo`}
              onLoad={() => setImageLoaded(true)}
              onError={() => {
                console.warn(
                  `[CompanyLogo] Failed to load logo image for "${companyName}", falling back to initials avatar.`
                );
                setImageFailed(true);
              }}
              className={`w-full h-full object-contain transition-opacity duration-150 ${
                imageLoaded ? 'opacity-100' : 'opacity-0'
              }`}
            />
          </>
        ) : (
          <span>{initials}</span>
        )}
      </div>
      {hasUsableImage && logoSource === 'LOGO_DEV' && (
        <a
          href="https://logo.dev"
          target="_blank"
          rel="noopener noreferrer"
          className="text-[10px] text-github-secondaryText hover:text-github-blue transition-colors"
        >
          Logos provided by Logo.dev
        </a>
      )}
    </div>
  );
};
