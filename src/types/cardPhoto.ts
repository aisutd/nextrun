export type CardPhotoTransform = {
  scale: number;
  x: number;
  y: number;
};

export type CardPhoto = {
  originalUri: string;
  cutoutUri: string | null;
  mode: 'cutout' | 'framed';
  transform: CardPhotoTransform;
  updatedAt: number;
};

export const DEFAULT_CARD_PHOTO_TRANSFORM: CardPhotoTransform = {
  scale: 1,
  x: 0,
  y: 0,
};
