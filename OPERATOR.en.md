# RFE Analytics Studio Operator Guide

Version 1.11.0. Each live or demo bench keeps its own connections, plans and measurements.

## Getting started

1. Open Workbench and select Demo mode to enable the simulator.
2. Choose Demo experiment. Review its steps in Experiment, then start the recipe.
3. Open Results, select the completed run and open a series. The project folder holds the data and run log.
4. Choose Help → Start a guided session and follow First run. Press F1 for help with the current screen.

## Diffraction

Open **Analysis → Diffraction · XRD and SAED**. No live instruments are required. Select the local folder containing `PDF2.DAT` or the root containing `Pcpdfwin/PDF2`. Studio remembers this location, reads active cards in the 80-byte PDF‑2 1999 format and builds an in-memory reflection index on first comparison. Search by card number, formula or name. Reference rings use reciprocal angstroms unless a camera constant is available.

- **Open XRD** reads one increasing 2θ scan in degrees up to 64 MiB from Bruker RAW1.01, coupled RAW4.00, UXD, single-scan BRML with five-field Datum records, XRDML, XY, XYE, CSV, TXT or DAT. Supply angle and intensity in the first two text columns. Export individual ranges as XY. Check λ in Å, especially when Studio defaults to 1.5406 Å. First-order d = λ / (2 sin θ).
- **SAED image** reads PNG, TIFF, JPEG or BMP up to 64 MP. Click the beam centre, mask its radius and enter K in Å·px, or calibrate by clicking a known ring and entering d in Å. In the small-angle approximation d = K / R. Choose Measure spot to inspect individual reflections.
- **Micrograph FFT** takes the HRTEM pixel pitch in Å/px. Studio applies a Hann window to a central square of side N up to 4096 pixels and uses K = N × pitch. Use square pixels. Image analysis averages complete circles and matches ring positions. It does not determine the zone axis or composition from electron intensities.

Set the peak threshold and relative d tolerance, then calculate. Up to 100 strong peaks are used. Select candidates to compare the teal measurement with orange reference lines and review d errors and possible hkl assignments. At least two peak matches are required. Residual candidates use peaks unexplained by the leading XRD match. Compare scores within each group only.

Check two to six XRD phases and estimate their proportions. Nonnegative least squares fits the matched peak heights. Signal fractions are normalized fit coefficients. Mass fractions are estimated among the selected crystalline phases only when all cards have RIR values, by dividing coefficients by RIR and normalizing again. Check the relative residual, missing strong lines, preferred orientation, peak overlap and calibration. This preliminary estimate excludes amorphous content and does not perform Rietveld refinement. Export CSV to record settings, peak matches and mixture results.

### Rietveld refinement

Open **Rietveld · CIF** in the diffraction window. Use the current scan or open a new powder scan. Choose **Si / SiC example** and **Refine** for a reproducible 62/38 mixture with counting noise. For your own measurements load one to eight structures from CIF files. Each block needs cell dimensions, atomic coordinates and symmetry operations or a space group. Verify the origin choice, site multiplicities, cell masses and volumes. PDF‑2 is optional.

Enter λ in Å, the 2θ range, initial FWHM and zero shift in degrees, and the Lorentzian fraction η. Use Poisson weights for raw counts or uniform weights for processed data. The fit optimizes nonnegative phase scales, quadratic background, common pseudo-Voigt shape and offset. Optional isotropic cell changes are limited to ±0.5% per phase. Atomic positions, occupancies, isotropic displacement factors and structure factors remain fixed. [Hill–Howard fractions](https://journals.iucr.org/paper?buy=yes&cnor=a27810) use scale × cell mass × refined volume. Compare measured points, calculated profile, residual, Rp and Rwp. CSV includes individual phase contributions.

#### Radiation and film texture

Choose **Film example → Refine** to fit 62% Si with (111) texture and r = 0.68, and 38% 3C-SiC with (001) texture and r = 0.78. Both start at r₀ = 0.85. Select **Show Kα1 and Kα2** and zoom to 87–91°. The two contributions plus background reproduce the calculated curve. Disable texture for both phases and refit to compare fractions and Rwp.

Single-wavelength mode is the default when opening a scan. Keep it for monochromatic or Kα2-stripped data. For an intact doublet choose **Doublet from file** when both wavelengths and the source ratio are available in Bruker RAW1.01, RAW4.00, UXD or XRDML. Tube metadata can survive stripping. **Cu Kα** uses approximate values of 1.5406 Å, 1.5444 Å and 0.5. Check these against instrument calibration. For manual entry enable the doublet, set λ1 < λ2 and specify integrated source intensity ratio 0 < I2/I1 ≤ 1. Components share shape and shift, with independent Bragg angles and Lorentz–polarization factors. Their source weights sum to one. [GSAS-II source model example](https://github.com/AdvancedPhotonSource/GSAS-II/blob/main/GSASII/GSASIIfpaGUI.py).

Select each phase row and choose **No texture**, **Fix r** or **Refine r**. For a symmetric Bragg–Brentano scan enter the plane indices (h k l) whose reciprocal-space normal defines the preferred orientation axis. Enter a fixed or initial value 0.2 ≤ r₀ ≤ 5. At r = 1 orientation is random. Values below 1 enhance normals along the axis and values above 1 enhance transverse normals. Studio applies the [March–Dollase correction](https://www.iucr.org/__data/iucr/powder/Erice2011/day8/d1/maud.pdf#page=14) to individual reflections before grouping equal spacings. Check starts on both sides of 1. A start at exactly 1 uses 0.9 to avoid a vanishing derivative in cubic phases. With only one orientation response, fix r independently or widen the interval. A split doublet alone does not provide a second orientation.

#### Grazing incidence and substrate

Choose **GIXRD example → Refine**. The simulator uses a textured film of 62% Si and 38% 3C-SiC, 800 nm thick, with α = 1.5°, μ = 240 cm⁻¹ and a bare substrate scale of 1.25. Zoom to 32–54° to see substrate peaks near 38.4° and 44.7°. The **Film and substrate** checkbox toggles the two curves. To compare residuals without the substrate, choose **Remove substrate** and refit.

1. Load the sample scan and add only the coating phases via **Add CIF**. Check the range and source on **Radiation and profile**.
2. On **Film and substrate**, select **Film · GIXRD** for fixed incidence or **Film · θ/2θ** for a symmetric finite layer. **Bulk · θ/2θ** retains the original thick sample model. The earlier **Film example** isolates texture and the doublet.
3. Enter the incidence angle α relative to the surface in degrees. Check any imported value against the instrument log. Studio recognizes constant Omega in XRDML, fixed Theta in detector-only UXD and Theta/Omega drive positions in supported RAW4 detector scans. For XY enter α manually. Opening a new sample resets the layer and substrate.
4. Enter thickness t in nm and the film's linear attenuation coefficient μ in cm⁻¹ for this radiation. Multiply mass attenuation in cm²/g by film density in g/cm³ to obtain μ. Zero gives the transparent limit. Both t and μ stay fixed. If known, enter the critical angle αc to check incident and exit angles after zero correction. This limit does not correct refraction.
5. Select **Substrate…**. Supply a bare scan taken with the same geometry, radiation, angular calibration and processing. Remove instrument background. Studio interpolates within its measured range and applies the film transmission. Alternatively, select one CIF block for a thick, randomly oriented polycrystalline substrate with a fixed cell. Its FWHM can be shared or set separately. The source, offset and η are shared. **Auto** fits an independent nonnegative substrate scale. A positive entry fixes it.

The reported **T** range describes attenuation along both beam paths. In CSV, `film` plus `substrate` (when present) plus `background` equals `calculated`. The two emission components sum to the film signal. CSV includes both angles, effective film path in µm and transmission per point. Substrate intensity is excluded from the film weight fractions. The 1σ estimate includes correlations with a fitted substrate scale. Uncertainties of the bare scan, α, t and μ are excluded.

For coplanar GIXRD the exit angle β = 2θ − α. In symmetric scans α = β = θ. With `k = 1/sin α + 1/sin β` and t in cm, `T = exp(−μtk)`. The effective film path is `(1−T)/(μk sin α)` converted to µm, approaching `t/sin α` for zero μ. For a CIF substrate the factor is `2T/(k sin α)`. A measured bare reference already includes the geometry factor. In GIXRD the March–Dollase correction is averaged over azimuth around the scattering vector tilted by θ − α for each emission line. [IUCr geometry and attenuation equations](https://onlinelibrary.wiley.com/iucr/itc/Ha/ch5o4v0001/sec5o4o3o1/).

Use **Film · GIXRD** for a flat homogeneous layer fully intercepting the beam, sufficiently above the critical angle. Both emission components share one μ. [Thin-film diffraction limitations](https://www.mdpi.com/2079-6412/6/4/54).

#### Wave GIXRD

Select **Film and substrate → Layer example → Layers…**. From air to substrate the simulator has 24 nm Si, a 4 nm spacer and 11 nm 3C-SiC. The orange line marks α = 0.255°. The teal curve shows calculated specular reflectivity R for λ₁ on a log scale. The dashed curve shows the top interface. This preview is a separate angle scan. Select **Apply → Refine** to fit the fixed-angle diffraction pattern. Expect approximately 62% Si and 38% 3C-SiC.

1. For measured data, open the scan and add the film CIFs. Check the radiation, select **Wave GIXRD**, set incidence α relative to the surface and open **Layers…**. Incidence and exit angles can fall below αc but must remain positive.
2. Select a row and edit thickness t in nm, critical angle αc in degrees at λ₁ and linear attenuation μ in cm⁻¹ below the table. Check the initial values against material data. Setting both αc and μ to zero gives the optical properties of air. **Duplicate layer** inserts a copy below the selection. Move rows up or down to reorder 1–24 layers.
3. Assign one CIF phase, **All CIF phases** for a mixture or **Optics only** for a spacer without powder peaks. Each phase needs at least one layer. Its mass is distributed in proportion to assigned thicknesses. Removing a phase leaves its dedicated layers as optical spacers.
4. Enter αc and μ for the semi-infinite substrate even if there are no substrate peaks. To include diffraction from the substrate, also load its blank scan or polycrystalline CIF on the main tab. **Cancel** preserves the previous model and fit. **Apply** transfers the new settings. Loading a new scan resets the stack.
5. Compare refinements with **Multiple reflections and interference** on and off. Turning it off keeps refraction, attenuation and single-pass interface transmission. **Layer contributions** toggles the individual profiles. CSV includes the layer order and assignments, reflectivities, contributions, effective paths and shifts for each wavelength. The column `layer_j_shift_k_deg` gives zero-corrected external 2θ minus its internal equivalent in layer j for component k. The `substrate_relative_k` factor is relative to the bare substrate and can exceed one.

**Model and limits.** Studio uses `n = 1 − δ + iμλ/(4π)` in consistent units, with `δ₁ = 1 − cos(αc)`. For a close doublet away from absorption edges, δ scales as λ² and both wavelengths share μ. The tangential wavevector is conserved. Its normal component is `k₀√(sin²α + n² − 1)` on the decaying branch. The direct branch uses the real wavevectors for peak positions and texture tilt. [Refraction in grazing-incidence powder scans](https://journals.iucr.org/j/issues/2021/04/00/kc5126/index.html).

Parratt recursion gives interface amplitudes. Each layer uses the depth average of the incident intensity times the reciprocal intensity from the detector direction. [Standing waves and multiple reflections](https://www.classe.cornell.edu/~dms79/D-lineNotes/DWBA-pedestrian-guide.html). Powder crystallites scatter independently. Thickness, αc, μ and σ are fixed and their uncertainties are excluded from mass fraction errors. For strongly shielded layers check the stability of fractions at another incidence angle.

**Interface roughness.** Enter RMS height σ in nm at the top of each layer, starting at the free surface. The substrate has its own σ for the final interface. Zero gives smooth interfaces. For nonzero σ the preview adds an all-smooth reference. CSV records `top_roughness_nm` and `substrate_roughness_nm`.

The small-roughness approximation multiplies each Fresnel reflection amplitude by `exp(−2 kz₁ kz₂ σ²)` before recursion in both directions. [Névot–Croce correction](https://journals.iucr.org/s/issues/2015/01/00/fv5024/index.html). Studio limits σ to half the thickness of each adjacent finite layer and rejects excessive exponential growth for evanescent waves. These safeguards cannot establish physical validity. The model excludes diffuse scattering, correlated surface heights and footprint spillover.

#### Epitaxial superlattice

In the Rietveld window select **Superlattice → Si / SiGe example → Calculate**. The simulator uses eight periods of 5 nm Si and 4 nm Si₀․₆₅Ge₀․₃₅, with 1.8% tensile normal strain in the second layer, α = 2.5° and Cu Kα radiation. Expect orders −1, 0 and +1 near 54.109°, 55.717° and 57.388° for (113) at λ₁. These are synthetic data.

1. Open a fixed-incidence scan and add the CIFs for the period. Select **Coherent model (001)**. Set h, k, positive l, the repeat count and σ∥ in Å⁻¹. The latter is the Gaussian intensity acceptance width along Q∥. Interface roughness is specified separately in nm.
2. Open **Period layers…**. Set α and enter one period from top to bottom. Assign one CIF phase per layer. Specify normal strain ε⊥ in percent relative to the CIF. Positive values extend the crystal along the (001) normal. Match the in-plane a, b metric and the crystallographic origins across CIFs. Use zero strain if already included in the CIF. The entire list repeats, including the first top σ. The optical substrate occurs once. Limits are 24 layers per period and 256 in total.
3. Check λ, the 2θ window around a single reflection, zero shift, instrumental FWHM and η. **Calculate** fits a common positive scale and linear background. **Refine layers…** also fits selected structural parameters. Powder mass fractions and texture are unavailable in this mode.
4. **Independent layers** shows the sum of layer intensities without cross terms at the same scale. Switching off multiple optical reflections keeps crystalline coherence. Use **Log scale** for weak peaks. Markers refer to λ₁. The table covers both wavelengths when enabled. Double-click a row to zoom. An allowed order can be extinct.
5. CSV records the repeat unit, predicted angles, external Q∥ and Q⊥, continuous order, measured and calculated profiles, residual, background, both intensity models and their difference `cross_term`. Negative values indicate destructive interference.

**Approximation.** The selected reciprocal-lattice harmonic retains complex CIF structure factors and a continuous lattice phase through the stack. Each layer integrates the incident and reciprocal fields against the lattice harmonic. Layer amplitudes are added before squaring for each wavelength. Gaussian smoothing of the harmonic boundaries uses the normal wavevector mismatch, assuming attenuation varies slowly over σ. The direct-branch spacing in the internal coordinate is `2π/Λ` for repeat distance Λ in matching units. See [kinematic superlattice amplitudes](https://journal-spqeo.org.ua/n1_2010/v13n1-2010-p001-007.pdf) and [finite crystalline layers](https://journals.iucr.org/j/issues/2026/03/00/te5130/index.html).

This coplanar model describes a single reflection for (001) growth. It excludes dynamical multiple Bragg scattering, a coherent substrate Bragg peak, dislocations and period variations. Use independently measured layer parameters and instrument resolution for experimental validation.

#### Automatic superlattice refinement

Choose **Superlattice → Si / SiGe example → Refine layers… → Offset start → Refine**. Expect approximately 9.001 nm for the 9 nm repeat distance and 1.796% for the second layer with 1.8% normal strain. The noisy example poorly constrains substrate roughness. Clear the substrate checkbox and repeat the fit to compare.

1. For measured data, define the initial stack under **Period layers…**. Check repeats, incidence, reflection, wavelengths and instrument resolution. Include the main peak and visible satellites. Use Poisson weights for original counts or uniform weights for processed profiles.
2. Open **Refine layers…**. Select thickness t and top interface RMS roughness σ in nm and normal strain ε⊥ in percent relative to the CIF. Substrate σ describes the final interface and is fixed by default. Clearing a checkbox restores that parameter from the current structure. The same variables apply to all repeats.
3. Set starting values and lower and upper bounds. The entire box must be valid. Maximum σ cannot exceed half the minimum thickness on either side, including period boundaries. Thickness must be positive and strain within ±20%. Fix independently measured parameters when possible.
4. Click **Refine**. You can stop the fit and adjust the bounds. Compare curves and Rwp using the same weights. Check stability at different starting points.
5. **Apply result** updates the model and plots. **Cancel** retains the previous result. Reopen **Refine layers…** to review estimates. Export CSV before changing the model or recalculating. It includes initial and final values, bounds, local 1σ, the maximum absolute correlation and its partner, status, both Rwp values and the `initial_calculated` curve.

**Interpretation.** Local standard errors are in the units of each row, including percentage points for ε⊥. Absolute correlation of at least 0.98 is flagged. Hover over the status for the partner. Weak sensitivity indicates a standard error of at least half the search interval or, for roughness, one third of σ. These are diagnostic thresholds. Standard errors are withheld for boundary and singular solutions. Low Rwp alone cannot establish uniqueness.

**Method.** [Variable projection](https://iopscience.iop.org/article/10.1088/0266-5611/19/2/201) fits the common scale and linear background at each trial structure. [Bounded nonlinear least squares](https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.least_squares.html) minimizes weighted squared residuals using σ² and a fixed convolution grid. Large initial residuals trigger additional joint strain and thickness offsets. Local derivative estimates exclude fixed parameter uncertainty, systematic errors and competing minima.

#### Joint refinement of GIXRD scans

Open one scan of the sample and set its incidence under **Period layers…**. In **Refine layers…**, choose **Add scans…** and select other measurements of the same structure and reflection. Studio reads incidence from metadata. For an XY file or a metadata correction, select the scan and edit **α, °**. Use at least two distinct incidence angles. **Simulated scans** adds 0.24° and 0.38° to the main 2.5° Si/SiGe tutorial scan.

Wavelengths, zero shift, FWHM, η and the 2θ window are shared. Each scan keeps its original points inside the window. Thickness, roughness and normal strain are shared across scans. Each scan has its own scale and linear background. Overall Rwp uses all points with the selected weights. Select a scan to see its curves, scale and Rwp. After applying the result, the CSV includes a scan summary and individual profiles. In the noisy tutorial data, adding two angles reduced the local 1σ for substrate roughness from 0.149 to 0.020 nm.

#### Joint GIXRD and XRR refinement

Open **Superlattice → Refine layers… → Add XRR…**. For the Si/SiGe tutorial, choose **Simulated XRR**. Select the first-column coordinate: 2θ, α or Qz in Å⁻¹. Plain text accepts intensity in the second column and optional positive intensity 1σ in the third. For data without uncertainties, counts use Poisson weights. For reflectivity as a fraction, select **Normalized R** to use an estimated error with 3% relative and 10⁻⁶ absolute terms.

Enable multiple reflections in the period settings. Enter the calibrated **FWHM α** for Gaussian broadening and **Full footprint α** for the fraction of the beam intercepted by the sample. Zero disables the corresponding correction. Monochromatic XRR uses its header wavelength or the GIXRD λ₁. Reflectivity uses [Parratt recursion with Névot–Croce roughness](https://journals.iucr.org/s/issues/2006/01/00/fh5363/).

Refine thicknesses, interface roughness and normal strain in the common period. Each XRR scan has its own positive scale and nonnegative constant background. The objective combines weighted residuals from both methods. Measurements with smaller errors carry more weight. Select any XRR scan to see its logarithmic profile and Rwp. After applying the result, export the two kinds of profiles, XRR uncertainties and Qz coordinates to CSV.

#### Layer electron density and absorption

Add XRR and enable **Refine electron density and absorption**. Choose **ρₑ, e/Å³** and **μ, cm⁻¹** per layer and enter the starting values and bounds. Initial values come from the layer's αc and μ. In the tutorial, **Offset start** also changes the optical starting values when enabled. Use **Simulated scans** to add more GIXRD incidence angles.

The optical model uses `δ = rₑ λ² ρₑ / (2π)`, `β = μλ/(4π)` in consistent units, and `δ₁ = 1 − cos(αc)`. Effective electron density and μ determine the optical fields. CIF supplies the crystal structure factors. The constant-μ approximation requires wavelengths within 1%. Use tabulated dispersion for a wider range. [Optical constants, electron density and absorption](https://journals.iucr.org/s/issues/2026/03/00/ye5076/).

The result table gives local 1σ, status and correlations. Weak absorption and narrow angular coverage can leave μ poorly constrained. Bound solutions suppress symmetric 1σ. **Apply result** updates the layer editor's αc and μ. The CSV includes ρₑ and μ for every layer, and bounds, estimates, 1σ and correlation for refined entries.

#### Joint refinement at different wavelengths

Choose **Superlattice → Multi-wavelength example → Refine layers…**. The example uses GIXRD at 1.5406 and 1.10 Å and XRR at 1.16 and 1.10 Å. Enable **Refine electron density and absorption**, then choose **Offset start → Refine**. The simulated SiGe absorption changes sharply between the two XRR energies across the Ge edge.

For measured data, attach the scans and enable **Tabulated dispersion**. Enter the formula of an optically active substrate, such as `Si` or `Al2O3`. Layer compositions use CIF site occupancies. Select each added scan to verify its wavelength. Leaving it blank uses the file wavelength or the reference λ₁. Each added GIXRD scan has its own 2θ interval and can enable a doublet from file metadata. GIXRD shares the zero shift and resolution settings. XRR uses its own wavelength for Qz conversion.

For each material, Studio normalizes sums of f₁ and f₂ at λ₁. In addition to these ratios, δ scales with λ² and μ with λ. Layer αc, ρₑ and μ refer to λ₁. The supported range extends to 30 keV and 10 Å. [Henke tables and PeriodicTable interpolation](https://periodictable.readthedocs.io/en/latest/api/xsf.html).

CSV includes reference parameters with local standard errors and each material's calculated δ, β and μ at the wavelengths used in the fit.

#### Anomalous GIXRD

1. Open **Superlattice → Ge K edge → Refine layers…**. The simulator combines a Cu Kα GIXRD doublet and matched GIXRD/XRR scans at 11,101 and 11,105 eV around the [Ge K edge](https://henke.lbl.gov/optical_constants/sf/ge.nff). The Si/SiGe stack has eight 9 nm periods.
2. Open **f′, f″ spectra…**. Select a row to center on its energy. Dashed vertical lines mark scans. Choose |F|², real and imaginary parts, the Friedel difference, δ, β or μ for the selected layer. **Go to f″ step** finds a nearby Henke pair ≤0.3 eV apart with a rise above 10%. This locates an approximate step. The actual edge is specimen dependent.
3. Enable **Refine electron density and absorption**, offset the starting values and refine. On a GIXRD scan enable **Compare with f₀**. The control keeps geometry and optical fields fixed and refits scale and background. Its Rwp is per scan. Extinction or a vanishing scale disables this comparison.
4. For measured scans, enable **Tabulated dispersion** and **f′ and f″ in GIXRD**. Set E₁ on the radiation tab. Additional scans accept E or λ. Zero restores the file value or λ₁. Check both wavelengths for doublets.

Each line uses `f₀(Q) + f′(E) + i f″(E)`, with f′ = f₁ − Z and f″ = f₂. The unit-cell sum includes occupancies, Debye–Waller weights and `exp(+2πi h·r)`. Layer amplitudes add coherently and doublet intensities add independently. XRR uses the same atomic data in the optical fields. Disabling **f′ and f″ in GIXRD** retains optical dispersion. Powder refinement uses f₀. [Sign convention and Friedel pairs](https://journals.iucr.org/d/issues/2002/11/00/ba5024/).

Elemental tables can miss compound-specific fine structure. Select **Import f′, f″…** to load both corrections in electrons for the selected element. Supply UTF‑8 CSV up to 8 MiB with header `energy_eV,f_prime,f_double_prime` or `energy_keV,f_prime,f_double_prime`. Use increasing energies and positive f″. Semicolon-separated decimal commas are supported. Raw fluorescence requires external processing.

**Layer-specific CSV** targets the selected layer number for imports and removals. Check assignments after reordering layers. Linear interpolation uses the layer table within its support, then shared element data, then Henke. **Reset CSV** removes all tables from the editor. Apply the preview, rerun the fit and apply the result to retain the tables until the primary scan changes. **Export spectrum…** includes the sampled curves and scan markers. The fit CSV lists the corrections, sources, complex F and control profiles.

#### Chemical shifts and energy resolution

1. Open **Superlattice → Ge edge shifts → Refine layers…** and select **Refine**. The simulator sets Ge shifts of −1.35 and +1.75 eV in two SiGe layers. The fit starts at zero. A Cu Kα doublet GIXRD reference accompanies three GIXRD/XRR pairs at 11,101.8, 11,103.1 and 11,104.9 eV.
2. For measured scans, enable **Tabulated dispersion**, **f′ and f″ in GIXRD** and **Layer edge shifts**. Select one element in each layer’s ΔE row. Enter the initial shift and bounds within ±100 eV. Check rows to refine. Unchecked shifts stay fixed. Use zero to keep a layer unchanged. All repeats share the same shift.
3. Select each scan and set **Energy FWHM, eV**. The example uses 1.6 for near-edge GIXRD and 1.2 for XRR. Zero gives monochromatic lines. Both doublet components use the same width. Angular resolution is separate. If the CSV already includes instrumental broadening, enter only the additional contribution.
4. Select a scan in the spectra window. The band shows its FWHM. The table gives line-center values. Check 1σ, bounds and correlations after refinement. Apply the result and export CSV. Sections `shift_layer` and `spectrum` record shifts, energies and widths. The spectrum CSV includes `lookup_energy_eV`.

Positive ΔE moves an edge to higher energy. Studio evaluates the selected element’s f′ and f″ at E − ΔE in the structure factor and optical constants, including the reference wavelength. Photon wavelength follows E. The entire atomic response shifts rigidly. The substrate keeps its original table.

Studio averages intensities over a Gaussian truncated at ±5σ with σ = FWHM / √(8 ln 2). FWHM can reach 100 eV. The entire band must fit within the model’s energy range. Integration splits at shifted table knots and allows up to 256 intervals per line. Spectral plots show the intrinsic shifted curves.

Check energies against a reference and measure on both sides of the edge. [Energy resolution and stability](https://journals.iucr.org/s/issues/2001/03/00/sl2007/) affect the interpretation of ΔE. A shift alone cannot identify an oxidation state.

#### Reference energy calibration

1. Open **Superlattice → Ge reference → Refine layers… → Calibration…**. The simulated monochromator reads 0.8 eV low. The six affected scans are selected. The independent Cu Kα doublet is excluded. Select only scans sharing the same offset.
2. Name the standard and enter the measured and reference energies of the same feature. Alternatively, open **Reference spectrum…** and load the [example CSV](examples/diffraction/Ge-standard.csv). Use UTF-8 absorption data μ(E) up to 8 MiB with increasing energies and header `energy_eV,mu` or `energy_keV,mu`. For decimal commas, use a semicolon delimiter.
3. Check the marker. For several transitions, set the window in eV and click **Find dμ/dE peak**. Studio needs at least nine points. It finds the strongest rising feature using a five-point derivative on a uniform grid and parabolic peak interpolation. Verify that the reference uses the same [XAS inflection point convention](https://www.nature.com/articles/s41597-026-07966-x).
4. Supply independent standard uncertainties of the measured edge and reference energy in eV, for example from repeated observations and the reference certificate. The peak finder does not estimate them. Zero excludes that contribution. The synthetic example gives 11,103.1 − 11,102.3 = +0.8 eV with √(0.04² + 0.03²) = 0.05 eV.
5. Check the raw and corrected energies. Select **Apply → Refine → 1σ breakdown…** for fit, calibration and combined uncertainties and sensitivity per eV. The second table gives B − A for refined shifts of the same element in different layers.
6. **Apply result** retains the calibration until the primary scan changes. Files and raw energies stay intact. Review newly added scans. To undo, select **Remove calibration** and refine again. Fit CSV includes the standard, source, raw and corrected energies, uncertainty components and pairwise differences.

In **Single point** mode one constant offset applies to the selected scans, including both components of any selected doublet. XRR angles from Qz use the original wavelength. Calibration changes photon energy before GIXRD and XRR calculations. A chemical shift moves only the selected atomic table. FWHM remains a separate line width.

Studio uses [first-order propagation with covariance](https://www.nist.gov/pml/nist-technical-note-1297/nist-tn-1297-appendix-law-propagation-uncertainty). The fit Jacobian and two profile evaluations at ±0.001 eV per coefficient give parameter sensitivities. Similar sensitivities reduce the common contribution to shift differences. These local uncertainties exclude width uncertainty and atomic table errors. A bound or singular solution prevents a symmetric 1σ estimate.

#### Multipoint calibration and drift

1. Select **Superlattice → Energy drift → Refine layers… → Calibration… → Multiple points**. The simulator measures three lines at 0, 20 and 40 minutes. To use your own data, name the reference set and enter points manually or select **Import points…**.
2. Follow the [CSV example](examples/diffraction/Ge-drift.csv). Use UTF-8, up to 1 MiB and 256 rows with the header `measured_eV,reference_eV,measured_1sigma_eV,reference_1sigma_eV,time_min`. Enter the reading, reference energy, both standard uncertainties in eV and elapsed time in minutes. Measurement uncertainty must be positive. Reference uncertainty may be zero. For decimal commas, use semicolon delimiters.
3. A linear scale requires two distinct reference energies. **Quadratic scale** needs three. For linear drift, enable **Time drift**, leave **t² term** off and measure a line again at a different time. Fitting both terms requires at least four independent equations. Extra measurements allow you to inspect residuals and χ²/ν. In the example the correction drifts by +0.01200 ± 0.00041 eV/min and the quadratic coefficient c₂/ΔE² is +0.00800 ± 0.00074 eV⁻¹. Here ΔE is half the range of measured reference energies. Both uncertainties are 1σ. The reference table was generated without random noise, so its residuals are close to zero.
4. Select scans on this scale. For drift, enter a representative time for each scan, such as its midpoint. Use the same time origin for all references and scans. Studio checks each line against the raw energy range and, with drift enabled, each time against the calibration interval. Leave the independent Cu Kα doublet unchecked. In the first GIXRD and XRR pair, different readings at minutes 4 and 10 both correct to 11,101.8 eV.
5. Review the corrected energies and their 1σ. Select **Apply → Refine → 1σ breakdown…**. The result CSV includes times, raw and corrected energies, reference points and residuals, normalization, scale coefficients, their covariance and parameter sensitivities.

Let x denote the reading relative to the midpoint of the measured energy range divided by the half-range. Normalize time τ the same way. Studio uses `E = E₀ + c₀ + c₁x + c₂x² + cₜτ + cₜ₂τ²`, omitting disabled terms. It first fits the standards by generalized least squares, updating measurement uncertainties using the local slope. The joint fit then uses the resulting scale across all selected scans. Repeated observations of an identical reference energy share the reference error and have independent measurement errors.

#### Nonlinear drift within a scan

1. Select **Superlattice → Scan drift → Refine layers… → Calibration… → Multiple points**. The [example table](examples/diffraction/Ge-time-drift.csv) has three reference lines measured five times. Enable **Time drift** and **t² term**. Quadratic time drift requires at least three distinct reference times. The full model needs five independent equations. Energy curvature and time curvature can be enabled separately.
2. Keep a single time for a short scan. For longer scans click **Set…** in the **Within scan** column. Enter the first and last times in minutes since the start of the series. Studio assumes equal time steps in full scan file order. A reverse scan may start at the later time in the file. All times must be within the reference interval.
3. If acquisition paused, select **Times CSV…** and supply a UTF-8 file of up to 16 MiB. Use one column headed `time_min` and one nonnegative timestamp per original point. Use strictly increasing or decreasing times. Decimal commas are accepted. An angular fit window retains the original timestamps. **Equal steps** interpolates between the two endpoints. **Single time per scan** retains the midpoint.
4. Open **19 → 9** for XRR 1. The energy at minutes 9 and 19 is 11,101.825 eV. It reaches a minimum of 11,101.800 eV at minute 14. The shaded band shows ±1σ of the energy scale. For a doublet select λ₁ or λ₂. Click **Apply** in both dialogs, then **Refine**. Canceling discards edits.
5. Select the scan in the edge preview. The green band shows the energy range over time and the blue band shows the line FWHM. The spectrum CSV gives the limits in `scan_energy_min_eV` and `scan_energy_max_eV`.
6. In the fit CSV summary the energy and its 1σ refer to the midpoint of the time interval. The profile rows give time, energy and 1σ for each point and line. For Qz input Studio reconstructs XRR angles using the nominal wavelength, then exports Qz using the energy at each point.

In the example the rate of change at minute 20 is +0.012 eV/min and the coefficient of squared time is +0.001 eV/min². Shift uncertainties include the shared covariance of all five coefficients. Exposure and timestamp uncertainty default to zero. Studio applies angular broadening at fixed photon energy before mixing photon contributions for each observation.

For nonzero FWHM Studio integrates the spectrum with Gaussian weights per point. For monochromatic lines it interpolates calculated profiles on six Chebyshev nodes per interval of up to 0.12 eV. Each shifted atomic table knot starts a new interval. Intervals with six or fewer observations use direct evaluation.

#### Exposure and timestamp uncertainty

1. Open **Superlattice → Exposure → Refine layers… → Calibration…**. For your own data select **Multiple points → Time drift** and enter the references. In **Within scan**, click **Set…** or open an existing interval. Try **19 → 9** for XRR 1 in the example.
2. Enter the first and last **exposure midpoints** in minutes from the common series origin. Add half the duration if your instrument records start times. **Exposure, s** and **Time 1σ, s** set the duration and timestamp standard uncertainty in seconds for the entire scan. The XRR 1 example uses 3 s and 0.4 s.
3. For variable durations click **Times CSV…**. The [XRR 1 example](examples/diffraction/Ge-exposure.csv) has 121 rows in original point order. The first point uses a shorter 2 s exposure and 0.2 s uncertainty. After the required `time_min` column, add `exposure_s`, `time_1sigma_s` or both in that order. Use semicolon delimiters for decimal commas. Missing columns retain the values entered in the dialog. **Equal steps** applies the first point’s settings throughout the scan.
4. Inspect the mean energy curve and ±1σ band. Each exposure including a ±3σ timing margin must fit inside the reference time range. Click **Apply** in both dialogs and **Refine**. Open **1σ breakdown…** to see **Timing 1σ** for parameters and layer shift differences.

Studio averages calculated intensity over a uniform shutter interval. For unequal durations normalize intensities and their uncertainties per unit time before import. With quadratic drift coefficient q, the mean energy differs from the midpoint energy by `q · (T²/12 + u²)` with duration T and timing uncertainty u in minutes. The intensity calculation follows the energy dependence of the profile over the interval, including both doublet components.

By default timestamp errors are independent Gaussian errors across points. The two lines of each point share a timestamp error. Reference times are assumed exact. After a preliminary fit Studio accounts for signal variation due to timing errors and refines again with fixed weights. The shared scale calibration contributes separately to parameter uncertainty.

The CSV summary reports the energy at the scan midpoint. For scans using exposure or timing uncertainty the profile rows include mean energy, `exposure_s`, `time_1sigma_s`, separate scale and timing terms, `signal_timing_1sigma` for the final model and `effective_1sigma` used for the second fit. Look for `timing_1sigma` and `timing_1sigma_eV` in the parameter and contrast tables.

#### Clock offset and timestamp correlation

1. Open **Superlattice → Clock → Refine layers… → Calibration… → Multiple points**. The example uses two GIXRD scans and two XRR scans near the Ge edge. The Cu Kα control stays on its own scale. Reference times and recorded timestamps remain unchanged.
2. Enable **Time drift**. A positive offset adds time to the recorded value. With Δt = +24 s, a reading at 10.0 min uses the reference scale at 10.4 min. For a known correction set **Δt, s** and clear **Refine clock offset**.
3. To refine the offset, check this box and enter the start and bounds in seconds. Both bounds must keep every exposure including the ±3σ margin inside the reference time range. You can leave all layer parameters fixed.
4. Set timestamp 1σ in **Within scan**. Choose **Across the series** for correlated errors across GIXRD and XRR, or **Within each scan** when the random clock error resets independently for each acquisition. Both modes use one Δt. Specify ρ from your timing data. At ρ = 0 errors are independent. At ρ = 1 timestamps in a group share one deviation expressed in units of their individual 1σ.
5. Click **Apply → Refine → 1σ breakdown…**. The **Whole series** row gives the offset and its uncertainty contributions in seconds. The simulator uses Δt = +24 s, ρ = 0.6 and layer shifts of −1.35 and +1.75 eV. Noise affects the recovered values. **Apply result** retains the fitted offset as the next starting value. Keep using the original timestamps.

Zero energy drift makes the clock offset unobservable. At nearly constant drift rates the effect of Δt may resemble a chemical shift. Check for strong parameter correlations, weak sensitivity and active bounds. Include scans from different times and drift rates. The fit omits symmetric 1σ estimates at active bounds and for singular solutions.

Pairwise time covariance for distinct points in one group defaults to `ρ · uᵢ · uⱼ` with a constant correlation between 0 and 1. The intensity covariance preserves the sign and nonlinearity of the response. The four nonconstant [Hermite modes](https://www.colibri.udelar.edu.uy/jspui/bitstream/20.500.12008/30382/1/uy24-20127.pdf#page=68) contribute factors of ρ, ρ², ρ³ and ρ⁴. The joint fit including background and scale uses a [covariance-weighted residual](https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.curve_fit.html). Overall Rwp includes the full covariance. Individual scan metrics use the marginal uncertainties.

CSV fields include `clock_offset_s`, `clock_1sigma_s`, `clock_status`, `timestamp_correlation` and `correlation_scope`. Profile rows keep the recorded `time_min` and the reference-scale `corrected_time_min`. Offset uncertainty is reported once for the series. Joint parameter uncertainties already include the effect of fitting Δt.

#### Correlation decay and parameter correlations

1. Select **Superlattice → Correlation decay → Refine layers… → Calibration… → Multiple points**. The simulation uses a +24 s offset, initial correlation ρ = 0.8 and decay time τ = 60 s. It includes a pause in the first Ge scan and a reverse XRR sweep.
2. Open **Preview ρ…**. Select a row to mark a pair of nearby uncertain timestamps on the graph. The pair 60 s apart has a correlation of about 0.294. Select **Within each scan** and the correlation between different scans drops to zero. Cancel restores your previous settings.
3. For real data set ρ and τ from clock measurements. With τ > 0, correlation between distinct timestamps in a group is `ρ · exp(−|tᵢ − tⱼ| / τ)` in seconds. Zero τ keeps the constant model. Zero ρ gives independent errors. The common time shift cancels in the lag.
4. Click **Apply** in the settings dialogs, then **Refine → Parameter correlations…**. The clock information fraction is the proportion of squared sensitivity to Δt that remains after accounting for the other free parameters. A value near zero means a combination of layer changes can mimic a time shift. Include scans at different drift rates or fix independently measured parameters. Use **1σ breakdown…** for total uncertainty.
5. Select a matrix cell to identify a pair. Negative values mean the estimates tend to move in opposite directions. A magnitude near one indicates a strong relationship. **Copy matrix** includes the parameter labels for pasting into a spreadsheet. An active bound or singular fit prevents a symmetric correlation estimate.

The [state-space representation of exponential covariance](https://gpss.cc/gpss17/slides/spde-lecture.pdf#page=24) handles ties, gaps and reverse scans in time order while preserving original point numbers. CSV includes `correlation_model`, `correlation_time_s`, `signed_correlation` and `clock_information_fraction` from zero to one. The local unit-χ² scales `clock_fixed_layers_scale_s` and `clock_profiled_scale_s` exclude reference uncertainty.

#### Checking individual reference points

Choose **Check reference…** on the multipoint energy calibration tab. To practise, import `examples/diffraction/Ge-time-drift.csv` and enable the quadratic energy scale, drift and t² term. In a test copy, reduce the measured energy in row 8 by 0.096 eV. Sort by decreasing |Δ / 1σ| and click **Go to source row** to review that measurement. Cancel the calibration dialog to discard the edit.

Studio omits one row at a time and refits the same model to the remaining points, updating the weights. Reference times retain their original values for any Δt. You can stop this check. It leaves the table unchanged and keeps every row in the final calibration.

- **Δ** is the certified energy minus the prediction for the omitted reading. Bars on the Δ plot show ±1σ of the difference. **Δ / 1σ** accounts for the shared uncertainty of repeated measurements with the same certified energy. This local estimate uses the final iteration’s weights. A large |Δ / 1σ| suggests reviewing the measurement, time and model.
- **Leverage** ranges from 0 to 1 and describes how much the calibration depends on the row, conditioning on correlated repeats at fixed weights. A valid endpoint may have high leverage if it alone constrains that end of the range. **Max. change** gives the largest change in correction at any remaining reference point.
- Circles indicate predictions within range. Triangles indicate extrapolation outside the energy or time range of the remaining data, used only for this check. Select an **Unavailable** row to see the reason, such as insufficient data or loss of rank. The corresponding numeric fields are blank in the CSV.

Select a plotted point to locate its table row or select a row to highlight its point. **Export CSV…** saves all rows in original order with model terms, original residual, prediction, uncertainty, leverage and status. Row numbers start at 1. The check uses [generalized least squares](https://home.iitk.ac.in/~shalab/regression/Chapter7-Regression-GeneralizedandWeightedLeastSquaresEstimation.pdf#page=6) and [uncertainty propagation with covariance](https://www.nist.gov/pml/nist-technical-note-1297/nist-tn-1297-appendix-law-propagation-uncertainty).

#### Checking residuals by scan

1. In **Refine layers…**, run a fit and choose **Residuals…**. Select a GIXRD or XRR scan. Point numbers start at one within the fitted range. GIXRD uses 2θ and XRR uses the angle of incidence α.
2. Compare **Observed − calculated** (ΔI) with **Weighted residual**. The latter uses the weights and correlations from the joint fit. With correlated errors, other points and scans can influence this value. For time-resolved scans, change the horizontal axis from angle to recorded or corrected time. Reverse sweeps retain their time order.
3. Review the RMS and mean of the weighted residuals. The lag-one autocorrelation r₁ measures how adjacent points vary together after subtracting the mean. It is undefined for constant residuals. **Go to run** restores the original order, highlights the longest same-sign run and selects its first point. A zero ends a run. Both statistics follow the original angular order regardless of sorting, filtering or the visible axis. Long runs can highlight regions where the background, peak position or layer model needs review.
4. Select a table row or click the plot. A ring marks the selected point. Triangles and ! mark points whose |z| exceeds the threshold. Here |z| is the absolute deviation of a weighted residual from the scan median divided by 1.4826 × MAD. MAD is the median absolute deviation from that median. When MAD is zero, all deviations from the median are flagged and the threshold control is disabled. The default 3.5 threshold is a visual aid. All points remain in the fit. A flag alone does not establish a measurement error.
5. **Flagged only** filters the table. **CSV for all scans…** saves every fitted point in the original order with ΔI, weighted residuals, |z|, threshold, flags, statistics and available times in minutes. The `time_source` field contains `point` for point timestamps and `scan` for a single scan time. A blank field denotes missing data. With a clock correction, `corrected_time_min = time_min + clock_offset_s / 60`.

#### Δχ² profile

1. Choose **Superlattice → Correlation decay → Refine layers…** and run the fit. In the diagnostics row choose **Δχ² profile…** and select a parameter. The SiGe example opens on the clock offset.
2. Set the range and point count. **Refit other parameters** optimizes the other selected parameters at each point. Clear the checkbox for a quick slice. Both modes refit scales and backgrounds. **Near minimum** suggests a range using the local sensitivity for the selected mode.
3. Click a row or a plotted point to inspect the fitted values. The threshold updates without recalculating. Signs ≤ and ≥ mark grid limits. A question mark marks an endpoint next to a gap. Use a denser grid if several regions are below the threshold. A stopped calculation can reuse completed points while the same fit is open.
4. **Use as start** transfers a row to the editor. Click **Refine** to run a new fit. **Export CSV…** saves the parameter values, Δχ² and any failure reasons.

Studio subtracts the original fit's weighted sum of squares. Weights, timing covariance and calibration remain fixed across the profile. Intervals use linear interpolation between sampled points. Use the threshold to inspect the curve and **1σ breakdown…** for uncertainty including the energy reference. See [profile likelihood in nonlinear regression](https://ethz.ch/content/dam/ethz/special-interest/math/statistics/sfs/Education/Advanced_Studies/course-material-1921/FinancialData/2710528_1_ruppert.pdf#page=144).

#### Portable GIXRD/XRR series

Choose **Save series…** under **Refine layers…**. A `.rfefit` file includes the scans, CIF unit cells, layer and radiation models, reference, timestamps, correction tables and parameter bounds. If a fit is available, the file includes its estimates and final Rwp. The maximum file size is 64 MiB.

On the receiving computer select **Superlattice → Open series…**. Studio verifies the format and SHA‑256 checksum and previews the included scans and model. Keep the original starting parameters or start from the saved estimates. After opening, choose **Refine layers… → Refine** to recompute the curves, uncertainties and diagnostics.

Use the terminal to check a file or reproduce the fit. Output defaults to JSON. Select `--format events` to include progress. Exit codes 0, 1, 2 and 130 indicate success, fit or export failure, invalid input and cancellation respectively.

```text
python -m studio fit-series "SiGe.rfefit" --check-only
python -m studio fit-series "SiGe.rfefit" --from-saved --csv "SiGe-refit.csv"
```

#### Batch refinement of saved series

1. Choose **Superlattice → Batch refinement… → Add series…** and select the `.rfefit` files. Studio uses their original starting values by default. **Start from saved estimates** uses the saved values when available.
2. Click **Refine batch**. An error appears in the affected file's row and the batch continues. **Stop** keeps completed rows and marks interrupted and unstarted series.
3. Compare overall **Final Rwp** and primary scan Rwp on **Series**. The overall Rwp uses all scans, weights and covariance for that file. Compare series acquired under similar conditions and using the same error model. Fixed models have scale and background fitted and produce an empty parameter list.
4. **Parameters** lists estimates, bounds, 1σ and its contributions. A dash marks an unavailable or inapplicable uncertainty. Status flags indicate bounds and strong relationships. **Export Excel…** writes all results to the **Series** and **Parameters** sheets. The series number links the sheets. Percentages and uncertainties are numeric cells.

```text
python -m studio fit-series-batch "SiGe-A.rfefit" "SiGe-B.rfefit" --from-saved --xlsx "SiGe-batch.xlsx"
```

The command returns JSON for every input by default. Use `--format events` for progress. Exit code 1 indicates a series or export error. Successful rows remain available in the report. Exit code 130 indicates cancellation.

After refinement, choose **Reference and tolerances…** and select the reference from the batch. Enter a maximum absolute difference for each parameter in its own units. Overall Rwp tolerance is in percentage points. For example, reference Rwp of 1.20% with a 0.10 pp tolerance accepts 1.10% through 1.30% inclusive. Leave a field blank to skip its check. Zero requires equality.

Studio matches the layer number or target, parameter, phase name, element and unit. Review the layer order and names in your input files. Checks compare fitted point estimates. The parameter table reports 1σ separately. Any failed check gives the series **Outside tolerance**. A missing estimate gives **Estimate unavailable** when no other check failed. The **Tolerances** tab and the exported summary show the status. The **Reference comparison** sheet includes reference values, estimates, differences and limits.

Choose **Save template…** after selecting a reference and at least one tolerance. The `.rfecompare` file stores the fitted reference values, source filename and tolerances. It can be opened on another computer independently of the original scan files. For the next batch, use **Open template…** before or after refinement. Every series in the batch is checked against the saved reference. **Clear list** keeps the open template. Edit its limits under **Reference and tolerances…** and save a separate file if needed.

Pass `--template` to apply the same checks from the terminal.

```text
python -m studio fit-series-batch "SiGe-A.rfefit" "SiGe-B.rfefit" --template "SiGe.rfecompare" --xlsx "SiGe-batch.xlsx"
```

JSON adds `tolerance_status` and `tolerance_checks` for each series, including the reference, fit value, deviation and limit. Rwp checks use percentage points (`pp`). Exit code **3** indicates an out-of-tolerance result. Fit or export failures take precedence and return **1**, with individual statuses still present in JSON. Missing estimates also return **1** when no violation was measured. An invalid template returns **2** before refinement starts. If requested, Excel is saved even when a tolerance is exceeded.

#### Diffraction check history

In an open project, batch refinement with a loaded `.rfecompare` template automatically writes a record to the project archive. If you apply the template after refinement, click **Save to project history**. From the CLI, add `--project "project folder"` alongside `--template`. JSON returns the path in `history_record`. A record holds the reference, limits, estimates and all series statuses, including interrupted series. A backup with project settings and runs includes these records.

Choose **Archive → Diffraction check history…**, then select a template and a metric. Changes to reference values or limits start a separate history. The horizontal axis orders series by when the check was recorded. The vertical axis shows the signed difference from the reference. Rwp uses percentage points. Dashed lines mark tolerance bounds. Click a point to select its row with the time and filename. **Outside tolerance only** keeps series with at least one violation. The selected metric and series each have their own status. Missing estimates appear as dashes in the table and have no plotted point.

#### Mass fraction uncertainties

**1σ, pp** is a local standard uncertainty in percentage points. Studio scales the weighted least-squares covariance by the weighted residual sum of squares divided by degrees of freedom. Propagation through the normalized fractions includes the volume change and correlations between phase scales, background, shift, shape, refined cells and texture. Fixed parameters are treated as exact. For two phases the absolute uncertainties are equal because their fractions sum to one. A dash and explanation indicate a single phase, a bound, a zero scale or ill-conditioned covariance. CSV includes the source settings, texture planes, r and its refinement flag, `wt_sigma_pp`, and the two background-free emission curves when enabled. [IUCr uncertainty propagation recommendations](https://www.iucr.org/resources/commissions/crystallographic-nomenclature/statdes/recomm.html).

The estimate assumes independent points and appropriate relative weights. Smoothing or model bias can distort it. Fractions are normalized over the included crystalline phases. The model excludes epitaxy, complex texture, amorphous content, angular variation in broadening and microabsorption. Verify results on standards before drawing quantitative conclusions. [Rietveld refinement guidelines](https://journals.iucr.org/j/issues/1999/01/00/gl0561/).

## Barriers and heterostructures

Open **Analysis → Barriers and heterostructures**. Select a model, then run Example or paste numeric columns from a spreadsheet. UTF-8 CSV, TSV, DAT and TXT accept one optional header and comments starting with #. Use semicolons or tabs for decimal commas. Set both limits or leave both empty. The optional comparison value is subtracted from the first reported metric. Export CSV to record inputs, settings, results and plotted values.

| Model | Input columns | Use |
|---|---|---|
| I–V | V, A | Cheung analysis of at least five increasing forward points with I ≫ Is. Check area in cm², temperature and effective Richardson constant. |
| C–V | V, pF | Negative reverse bias. Uniform nondegenerate n-type substrate. Use the effective density of states at the measurement temperature. Optional ideal series dielectric thickness in nm. Surface states are excluded. |
| I–V vs T | K, V, A | At least five temperatures with five forward points each. Review the per-temperature table. Limits apply to voltage. |
| Richardson | K, Is in A | Quadratic fit of ln(Is/T²) vs 1/(kT) and Gaussian correction. Inspect temperature range sensitivity. |
| Inhomogeneity | K, effective Φ in eV | Linear fit of Φ vs 1/(2kT) gives the mean and variance. |
| Activation | K, S/cm | Arrhenius slope for a single transport regime. |
| Quantum wells | nm, Ec in eV, m*/m₀ | One row per layer, including outer barriers. A common energy reference and a field in kV/cm define the profile. Check convergence with smaller mesh spacing and thicker outer layers. Fixed boundary values, single-band effective mass, no self-consistent charges or optical gain. |

The Ni/SiC/Si example uses [published parameters, page 77](https://pureportal.spbu.ru/files/135960009/_2025_1_.pdf#page=77) with synthetic data between 286 and 448 K, n = 1.15 and Rs = 35 Ω. It tests recovery of 0.82 eV, 86 meV and 43.21 A/(cm² K²). Original experimental traces are not included. Electrical barrier estimates require electrical measurements or layer parameters.

## Workbench

Select the operating mode and scan for instruments. Wait for protocol verification. Use the snapshot to check readings from the detected instruments.

In demo mode select Simulation → Virtual sample. The fields accept SI units and prefixes. You can export the profile as JSON. Results record the sample name and the model version. To use the new model with a recipe archived by an older simulator, detach the recipe from its source run.

Simulation → Start a guided session opens the current task. Open task section takes you to the relevant panel. Check task confirms a completed goal. Resetting the selected workflow requires confirmation.

In demo mode, choose Help → Learning examples. Select the electrical bench, two oscilloscope channels, or the S-100 spectrum. Studio runs the recipe in a separate simulator session, saves a new run under `demo` in the archive, and opens the results. Select the same example again to repeat it.

## Installation and updates

Diagnostics → Installation diagnostics checks the runtime architecture, program files, dependencies, write access to project and archive directories, and a short simulator run. From a Windows command prompt use `"Start Installed.cmd" diagnose-install`. On Linux run `.venv/bin/python -m studio diagnose-install` from the installed application directory.

Diagnostics → Archive compatibility checks project and archive formats against the current build. On Windows, Release → Check for updates uses the selected offline bundle. For a separate Linux project, pass `RFE_PROJECT="/path/to/project"` to the installer or run `python -m studio check-archive-update --project "/path/to/project"` from the new build.

For externally stored recordings, Studio checks the format and the SHA‑256 digests of the manifest, recording parts and file tree. For a legacy pointer without a tree digest, Studio verifies the manifest and parts and reports a warning. The report shows the stored path, the path resolved using any repaired links, and unavailable files or folders. If a recording is damaged, incompatible or unavailable, the installer keeps the active version.

To relink a recording, select it in the report, choose the folder containing its `recording.json` file, and select Verify and save path. Studio checks the saved digests, updates the path after successful verification, and checks the archive again for the same build. If the original drive is available again, select Run the check again.

For several recordings, choose Preview recording search and select a common folder. Studio searches the folder and its subfolders and displays the verified copies. In the Copy to save column, choose a path for each recording or leave it set to Skip. Verify and save selected paths opens a confirmation dialog with the old and new paths for each selected recording. Cancel returns to the preview and preserves the selection. After confirmation, Studio checks the checksums again and saves the paths that pass. The result shows which paths were saved and which checks failed.

Filtering by status preserves your selections. Select all unambiguous matches selects recordings with exactly one verified copy across the entire preview, including rows hidden by the filter. Choose the copy manually for recordings with multiple matches.

Selected only shows the selected recordings that match the status filter. The counter includes all selected recordings. Clear all selections clears your choices across the entire preview, including hidden rows.

Archive → External recording path history lists the time, old path, and new path for individual and batch saves. In Preview batch undo, select the recordings to restore. Restore selected paths rechecks their pointers and restores the paths that remain conflict-free. History records restored paths and conflicts detected after the preview. Remaining recordings appear the next time you open the preview. Restored paths appear as unavailable again if the original drive is disconnected.

Conflicts only shows conflicting rows and preserves the current selection. Select all conflict-free recordings selects eligible rows across the entire preview, including hidden rows.

Before restoring paths, Studio shows the current path and the path to restore for every selected recording, including rows hidden by filters. Cancel restoration returns to the preview and preserves the selection.

After partial undo, Studio shows which paths were restored and why conflicting recordings were skipped. Open operation in history highlights that operation in the recording path history.

After resolving a conflict, choose Retry skipped recordings. Review the current and restore paths of each skipped recording. Cancelling leaves the result open and the journal unchanged. Once confirmed, Studio rechecks the recordings from that operation whose paths still need restoring and displays the new result.

In the path history, select a partial undo or one of its retries and choose Open undo chain. The summary shows restored paths and remaining conflicts. The attempt history shows how the results changed.

Retry remaining conflicts shows the current path and the path to restore for every unresolved recording still eligible for restoration. Cancel retry returns to the chain and preserves the selection. After confirmation, Studio rechecks those recordings and updates the chain summary and attempt history.

Remaining conflicts only filters the chain summary. To recheck a subset, select its recordings in the summary and choose Retry selected recordings.

Review the current path and the path to restore for each selected recording in the confirmation dialog. Cancel retry returns to the chain and preserves the selection.

The counter shows the number of selected recordings. Select all remaining conflicts and Clear all selections apply to the entire chain summary.

Selected only shows checked recordings and combines with Conflicts only. The counter and Clear all selections include checked recordings in hidden rows.

## Connections

The GW Instek LCR-76100 uses the COM port assigned by Windows. The tested OWON ODP3063 and Rigol DS1202Z-E use USBTMC with NI-VISA. Set USB Device to Computer on the Rigol. The S-100 needs a compatible CCD SDK and a calibration file for the specific spectrometer if the wavelength axis is used.

## Experiment

Select the recipe and bench. Check the sample and wiring. Configure voltage and current limits for OWON, confirm the controlled channel and check its initial output state. In a sample series, confirm each change before the next run.

## Projects

Open a working folder from the Project menu. The `studio-project.json` manifest records the schema and the relative archive, plans, settings and resources folders. For a version 1 or 2 project, Preview migration shows the proposed changes. On confirmation, Studio keeps a backup of the original manifest beside the new one.

Use Shared and personal settings to edit the project title, startup plan, scale and theme. A personal override takes precedence. Clear the scale override or select Use project setting for the theme to inherit the project default. The dialog shows the source of each effective value.

When operators share a project folder, enter your name in Shared and personal settings. Studio merges edits to different fields and asks which value to keep for fields edited in both windows. Project → Shared settings history shows the operator and the values before and after each change.

Use Project → Shared recipe templates to publish the current recipe for other operators in the same project. If someone changes a template while you are editing, compare the revisions or save your version under another name. Project copies include shared templates and their history.

Choose a blank template, the current bench with its plans, or the electrical measurement template. The electrical template provides OWON, GW Instek and Rigol roles and a plan that reads their current values. The preview lists unavailable instruments. Studio records the origin of the template in the new project.

Use Create copy to select plans, resource files, recipe revisions and individual runs or recording sessions. Store calibration tables, LOAD corrections and reference backgrounds in the project resources folder. When a plan is saved inside the project, Studio stores internal file references relative to the project root. Copying converts existing internal references in selected plans and revisions. External files retain their original paths. Move the entire working folder when relocating a project.

## Results

Compare simulation with reference calibrates a virtual trace against a compatible series from a second run. For training, you can explicitly select a virtual reference. Save the JSON report for before-and-after metrics, valid bounds and file checksums. Points outside the shared range are excluded from the fit.

Choose a run, instrument and series. The Actions menu includes the bench snapshot, measurement report, data verification, method comparison and export. Report revisions record the source data.

In Build report, choose Full report, Summary or Measurements and limits. A custom template stores sections, metrics, sources and print settings in the project. A journal link opens the relevant entry or source reading. Studio verifies the source checksum before displaying the line.

Revision history shows the author and time of each save. Select a saved revision and use Continue from revision to edit a new draft. Studio writes a separate file linked to the earlier revision. Refresh the history if a conflict is reported. Use Print preview to check the layout. PDF output supports A4 or Letter, orientation, margins and page headers and footers. Long tables repeat their column headings on subsequent pages.

Open legacy TXT previews the format, encoding and record count. For a headerless CCD Tool table, select its X axis. For comma-separated CSV, select the delimiter explicitly. The archive retains the source file and its checksum.

Export to Excel, Export to CSV and Export to Parquet take the whole run or the selected series. A trace uses the selected cycle. Excel splits data across worksheets at the row limit. CSV and Parquet share a schema, and `row_index` is the original dataset row number. Each CSV or Parquet file has a companion provenance JSON. Use Export data provenance for a standalone report.

To attach a LIMS identifier, order number or measurement conditions to an open run, select Import external metadata and choose a JSON object. The provenance report includes the imported fields, source filename and checksums.

Save vector plot accepts width, height, background color and font. The plot identifies the run and, for traces, the cycle. Batch export adds a numeric suffix on name collisions and records each file's outcome in a manifest.

Pin a reference with an absolute tolerance, then select another series to compare. The result shows the number of points outside tolerance and outside the reference range. Export reference comparison produces a ZIP with differences for all matched points and source-file provenance. Narrow the X range when it has more than 250,000 numeric points.

Repeat configuration loads a recipe from the archive and checks each step's binding and the bench settings before running. New demo runs also record the simulator profile and the fault or replay state. Select Open source run in the new run to go back to its archive. To use the draft for a separate experiment, select Project → Detach recipe from source run.

Build review bundles up to eight selected series within a shared X range. Each chart has a CSV with the original numeric points and a source file entry in the manifest. When the comparison run is unavailable, the bundle retains the available series and reports why the others were skipped.

Diagnostics → Export long recording writes scalar readings for a selected recording index range. The CSV includes steps, timestamps, missed ticks and trigger markers.

## Instrument

Open the instrument panel and choose an action. Start with reading operations when checking a connection. For an external trigger capture, check the WAIT and STOP states. Consult the instruments' manuals for grounding, input selection and permissible levels.

For LOAD on the LCR-76100, use a passive standard with known R and X at the test frequency. Perform and enable OPEN and SHORT with the same test leads. Select R-X and internal triggering (INT) on the meter's measurement screen. In Studio, select Run compensation → LOAD · Studio, fill in the fixture ID, standard ID and nominal R and X in ohms, then save a new correction file. After fitting the sample, select Measure with LOAD correction and enter the same file and fixture ID. Keep the frequency, signal level and other bench settings unchanged. The correction applies to one frequency and one test fixture. Verify it against an independent standard before using it on a measurement series.

## Keyboard and appearance

The sidebar search matches page names, instrument models and addresses. Enter opens the first match and selects the corresponding connection when the match is unique. Use the top bar to go back and forward through recently visited pages.

Auto setup selects the supported action for the instrument. The E7-28 uses its internal autorange. Supported multimeter profiles can request autorange explicitly. On supported Rigol scopes, the auto setup command adjusts scales and triggering. The S-100 tests exposures and lets you apply the suggested value to the capture settings.

For supported read actions, open Waiting mode to select a threshold or stability, the polling interval and timeout. Stability uses the difference between the highest and lowest readings in a consecutive window. These settings carry over when you add the action to the recipe. Wait for trigger opens the S-100 external trigger or the Rigol DS1202Z-E Single arming setup.

`Ctrl+Shift+P` opens command search. Enter a command name or shortcut, select a match with the arrow keys, and press Enter. `Ctrl+1`–`Ctrl+9` open the sections. `F6` and `Shift+F6` move between the sidebar, workspace and status bar. Use the arrow keys, Home and End inside the sidebar. Tab and Shift+Tab move between controls. Edit shortcuts under Interface → Configure shortcuts.

Enable high contrast under Interface → Theme. Plot series use distinct colors and line styles. Contrast ratios shows the ratios for text, focus and plots. Studio remembers the theme and interface scale from 80 to 160% on this workstation. Use the scrollbars on compact displays. Moving to a control with Tab scrolls it into view.

## Diagnostics

Interface → Last error details shows the operation, instrument address, technical code and a suggested action. Diagnostics → View problems groups matching failures and shows the latest occurrence, Studio version and step number. The local history retains up to 200 records. Write errors appear separately.

Enable Diagnostics → Enable exchange log before reproducing an issue. View exchange log shows up to 200 recent events from two 2 MiB files. A record includes direction, time and a recognized command. Command arguments, instrument addresses and response payloads are omitted. Binary responses over 64 KiB are marked `binary_summary`. A `simulate` event represents a simulator operation.

Open Build support package, enter a short description and select the logs. Preview package contents shows the expected ZIP contents and reasons for skipped files. The ZIP uses a fixed set of diagnostic fields. Review the description before saving. Studio saves the package locally.

Environment diagnostics checks local components offline, shows the Python and library architectures, and links to documentation. Check compatibility uses the latest instrument scan. Verified firmware versions show their profile and operating limits. The saved report distinguishes unknown and missing versions.

## Long recipes and plots

Diagnostics → Open long recipe loads up to 20,000 steps. Open recipe search and select Go to step to scroll to an exact number. Drag adjacent rows as one block. Studio preserves step IDs, remaps cycle-table parameters and checks dependencies.

In Results, choose the points per series. The default is up to 16,000. Zooming loads the relevant CSV sections and displays the current X window. The overview keeps peaks and endpoints. Select Actions → Zoom into long trace to enter a range. Overlays support up to eight layers and 120,000 display points in total.

Diagnostics → Show load displays cache usage and evictions. Open large recordings accepts a sample range, worker count and prefetch depth. It displays running totals as parts finish. If a source part changes, Studio reports the change before presenting the final summary.

Show bottlenecks reports median, p95 and p99 for exchange, archive writes and UI processing. The default samples every eighth operation in each group. Set the experiment's profiling interval to 0 for timing-sensitive runs.

## Backups and archive relocation

Open Archive → Create backup. Select completed runs, long recordings, and optionally project settings, recipes and resources. A zero interval creates a one-time backup. Scheduled backups run while Studio is open and the same archive is selected. `backup.json` records sizes, checksums and skipped entries. An accessible relocated recording is included with its samples.

Restore project can restore selected datasets into the current archive or create a new project from a backup that includes project settings. Keep both versions preserves local data on a name conflict. Studio checks the data and rebuilds the archive catalog.

Move archive relocates a completed long recording according to its minimum age and size. The pointer records the new location and retention date. If the storage is unavailable, Studio reports the expected location. Retry an interrupted switch with the same settings.

Anonymize report previews the replacement categories and writes a separate copy. The export includes status and allowed numerical metrics. It omits free text, identifiers, figures and source links. Retention records the reason and date. An overdue date keeps the transfer restriction in effect. Public report copies include the retention status and date.

## Qualification and commissioning

In Release → View support, open the saved register, import a live scan report or run readback checks after scanning the bench. The register records checked operations, evidence and instruments still awaiting qualification. The commissioning report matches the Studio version, OS, architecture, device identity and address to the saved evidence.

Check build shows its platform, channel, dependencies and build ID. Use `python -m studio.releases archive BUNDLE FILE.zip` to package a verified bundle. Identical bundle content produces the same ZIP in the same packaging environment. Check for updates flags a conflict when the version already installed has a different build ID.

Trial migration checks recipes, resources, the project and an archived run or legacy TXT/CSV files. Save the report to a new file. It records missing adapters and resources, archive integrity and the target version.

In Commissioning readiness, specify the critical instruments. The report lists each criterion, roadmap coverage, changes in this version and open limitations. Rescan and regenerate the report if a critical instrument goes offline. Press F1 for help on the active screen. Select the maintenance role to see diagnostics and commissioning guidance. The guide revision appears below the role selector.

## Research methods

Open Methods, define a profile and review the generated recipe. Enable `drift_percent` to repeat the first voltage at the end of an electro-optical series and compare peak intensity at the same setpoint. Each spectrum records the setpoint, the measured voltage and the related step.

For impedance under illumination, specify the source channel, minimum S-100 intensity, settling delay and frequency range. Select `gw` for the LCR-76100 in INT mode or `e7` for an E7-28 segmented sweep. Studio checks illumination before and after the sweep. The simulator generates the virtual sample spectrum so you can test the threshold. Qualify the complete instrument setup before a live run.

For a supply transient, choose a Rigol DS1202Z-E channel, trigger threshold and `POS` or `NEG` slope. The OWON output must be off at the start. The waveform uses the scope trigger as the time origin. Studio records the end of the switching command separately using the host clock.

For a sample series, enter the measurement order and operator. Confirm repeated sample codes. Archived results retain the position in the series and the repeat number per sample. To compare methods, choose frequency traces in Results, select the cycles, specify a frequency tolerance and choose a metric. The saved JSON includes both steps' settings, their revisions and the matching results.

## Additional instruments and analysis

Scan Connections first. If an instrument stays undiscovered, enter its resource address in connection settings. Studio selects a profile using the `*IDN?` reply. For an unrecognized model, use Other SCPI instruments and enter one query from the instrument manual. Actions from each panel can be added to a recipe. The additional supplies expose output readings. Switch off the generator output before setting its waveform and level.

Open Analysis → Custom function editor to write a formula, check its syntax and run it on the example signal. For arguments `signal, width`, enter sources such as `y, 15`. The sources `x` and `y` use the series coordinates and readings. Assign the result to `out`, an optional new axis to `axis` and scalar metrics to `metric_*` variables. Press **Ctrl+S** to save the function to the project.

In Results, select a run, a series, a cycle and, if needed, an X range. Choose Actions → Apply a function to the series, select a project function and press **Ctrl+Enter**. Export CSV to a separate directory. The companion `.lab.json` records the source code, arguments, selected input and checksums.

To compare runs, choose Actions → Batch analysis. Select a saved function and 2–16 runs. Traces use the selected cycle and X range across runs. Scalar measurement series use all their readings. The table shows each failed match and its reason. Use the Plot column to show or hide curves and Export metrics table to save one CSV with a JSON companion.

Choose a reference curve and turn on Show deviations to plot each compatible run minus the reference. Studio uses linear interpolation at reference coordinates within the shared X range. Comparisons require strictly increasing X and at least three reference points in the overlap. The metrics table and export include RMSE, mean deviation, maximum absolute deviation and the reference run.

Set either or both tolerances for RMSE and maximum absolute deviation in the output units. A blank field disables its check. Equality with a limit is within tolerance. Exceeding any configured limit marks the run out of tolerance. The export records the limits and the status for each comparable row.

After selecting the reference curve, choose Save template. The JSON file contains its samples, the function and its dependencies, the input bindings, the series settings and the tolerances. To check new archived runs, choose Analysis → Apply batch analysis template, select the JSON file and select the runs. Studio restores the saved reference and tolerances.

To check tolerances after each complete run, attach a template under Experiment → Analysis template and save the recipe. Studio uses the series and cycle in the template. Enable raw recording for traces. In Results → Actions → Analysis template check, open the archived report with metrics, limits and status. Run the entire recipe after an interruption to perform the check.

Open Archive → Analysis template check history. Select a template by name and checksum to view the RMSE and maximum deviation trends. Out of tolerance only filters both the table and the plot. Export history to CSV saves the rows selected by those filters.

Combine sample and date filters with the tolerance filter. Both dates are inclusive in local time. Double-click a table row or click a plot marker to open the source run in Results.

Dashed lines show the archived tolerances. Red triangles mark measurements that exceed the corresponding limit. The By sample tab divides within-tolerance checks by all checks with a verdict for the selected template and period.

Sample summary to Excel saves the pass rates, the filtered run list and the filter settings. Charts to PDF creates one page per template revision with data and uses the same filters as the run list.

Once all jobs in a sample series reach a final state, Studio saves Excel and PDF reports under `series-reports` in the project archive. Find the links under Methods → Sample series results. A template tolerance failure after a successful acquisition is recorded and the series queue continues.

## Command line

Use `validate` to check a recipe and `run` to execute it. Add `--demo` for the simulator or use `--stand` to select an instrument bench. Live operations that can change instrument state require `--allow-changes`. You can pass commands to `Start Portable.cmd`, for example `Start Portable.cmd validate examples/demo-1000.json --demo`.

Use `--format json` for a single result object and `--format events` for newline-delimited events. Read `exit_code` or the process exit code. Codes `0`, `1`, `2`, `3` and `130` indicate success, execution failure, invalid input or failed preflight, a result outside tolerance and cancellation, respectively.

`--set NAME=VALUE` takes precedence over `--params file.json` and the recipe default. The archive records effective overrides and their sources. A graceful interruption saves data collected so far and the `cancelled` outcome.
