from gcrp.geometry import cone_polygon_intersects


def test_footprint_contains_cone_and_wraps_ra():
    assert cone_polygon_intersects([359.9,.1,.1,359.9],[-.1,-.1,.1,.1],0,0,.01)


def test_footprint_intersects_edge_without_centre_or_vertex_inside():
    assert cone_polygon_intersects([-.2,.2,.2,-.2],[.04,.04,.06,.06],0,0,.05)
    assert not cone_polygon_intersects([-.2,.2,.2,-.2],[.08,.08,.1,.1],0,0,.05)


def test_opposite_hemisphere_not_projected_onto_cluster():
    assert not cone_polygon_intersects([179.9,180.1,180.1,179.9],[-.1,-.1,.1,.1],0,0,.05)
