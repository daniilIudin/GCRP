from dataclasses import dataclass
import math
import numpy as np


@dataclass(frozen=True)
class Region:
    ra: float
    dec: float
    radius_deg: float
    reason: str = "User-defined research footprint including field"

    def __post_init__(self):
        if not all(math.isfinite(x) for x in (self.ra, self.dec, self.radius_deg)):
            raise ValueError("Non-finite region")
        if not (0 <= self.ra < 360 and -90 <= self.dec <= 90 and 0 < self.radius_deg <= 90):
            raise ValueError("Invalid ICRS cone")

    def adql(self, ra="ra", dec="dec"):
        return (f"1=CONTAINS(POINT('ICRS',{ra},{dec}),"
                f"CIRCLE('ICRS',{self.ra:.12f},{self.dec:.12f},{self.radius_deg:.12f}))")


def offsets(ra, dec, ra0, dec0):
    """Gnomonic tangent-plane offsets (degrees), exact angular separation."""
    a, d, a0, d0 = map(np.deg2rad, (ra, dec, ra0, dec0))
    da = (a - a0 + np.pi) % (2*np.pi) - np.pi
    cosr = np.sin(d)*np.sin(d0) + np.cos(d)*np.cos(d0)*np.cos(da)
    x = np.rad2deg(np.cos(d)*np.sin(da)/cosr)
    y = np.rad2deg((np.sin(d)*np.cos(d0)-np.cos(d)*np.sin(d0)*np.cos(da))/cosr)
    r = np.rad2deg(np.arccos(np.clip(cosr, -1, 1)))
    return x, y, r


def default_region(cluster):
    if cluster["ra_deg"] is None or cluster["dec_deg"] is None:
        raise ValueError("Catalogue entry has no centre; region must be supplied")
    values = {p["parameter"]: p["value"] for p in cluster["literature"]
              if p["source_id"].startswith("harris") and p["value"] is not None}
    if not values:
        angular=[p["value"] for p in cluster["literature"] if p["parameter"]=="angular_major_diameter" and p["value"] is not None]
        radius=max(.02,max(angular,default=0)/40)
        return Region(cluster["ra_deg"],cluster["dec_deg"],min(radius,90),
            "max(0.02 deg, 1.5 published major diameters); angular footprint for objects without Harris radii, editable")
    rh = values.get("half_light_radius", 0) / 60
    rc = values.get("core_radius", 0) / 60
    concentration = values.get("king_concentration")
    tidal = rc * 10**concentration if concentration is not None and rc > 0 else 0
    radius = max(0.5, 10*rh, 1.5*tidal)
    return Region(cluster["ra_deg"], cluster["dec_deg"], min(radius, 90),
                  "max(0.5 deg, 10 Harris half-light radii, 1.5 Harris King tidal radii); editable, not a membership boundary")


def cone_polygon_intersects(ra,dec,ra0,dec0,radius_deg):
    """Intersection with a small sky polygon, exact gnomonic cone projection.

    Boundary vertices are the archive's piecewise great-circle footprint.
    Handles RA wrap; polygons crossing the projection horizon are rejected for
    review rather than being silently projected onto the opposite hemisphere.
    """
    ra=np.asarray(ra,float);dec=np.asarray(dec,float)
    if len(ra)<3 or len(ra)!=len(dec):raise ValueError("Invalid image footprint")
    x,y,r=offsets(ra,dec,ra0,dec0)
    _,_,extent=offsets(ra,dec,ra[0],dec[0])
    if np.max(extent)<90 and r[0]>radius_deg+np.max(extent):return False
    if np.all(r>90) and radius_deg<89:return False
    if np.any(r>=90):raise ValueError("Image polygon crosses tangent-plane horizon")
    radius=np.rad2deg(np.tan(np.deg2rad(radius_deg)))
    points=np.c_[x,y];next_points=np.roll(points,-1,axis=0)
    edge=next_points-points
    projection=np.clip(-np.sum(points*edge,axis=1)/np.maximum(np.sum(edge*edge,axis=1),1e-30),0,1)
    nearest=points+projection[:,None]*edge
    if np.min(np.sum(nearest*nearest,axis=1))<=radius*radius:return True
    inside=False
    for a,b in zip(points,next_points):
        if (a[1]>0)!=(b[1]>0) and 0<a[0]+(b[0]-a[0])*(-a[1])/(b[1]-a[1]):inside=not inside
    return inside
