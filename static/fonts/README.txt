Fonts LinkGuard brings along, so that it looks the same on a network without internet access.

atkinson-next-*.woff2   Atkinson Hyperlegible Next, variable weight 200 to 800. Licence: OFL-atkinson-hyperlegible-next.txt
source-serif-*.woff2    Source Serif 4, variable weight 200 to 900. Licence: OFL-source-serif-4.txt

One change was made to atkinson-next-latin.woff2: the zero has no slash by default, and the original
slashed zero is still there as the OpenType feature "zero". The style sheets switch it on for web addresses
(font-variant-numeric: slashed-zero), where a 0 must not be taken for an O. Everything else is unchanged.
