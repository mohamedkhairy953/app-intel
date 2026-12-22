from app_intel.embeddings import EMBEDDING_DIM, vector_literal


def test_vector_literal_formats_a_pgvector_value():
    assert vector_literal([0.5, 1.0, -2.0]) == "[0.500000,1.000000,-2.000000]"


def test_fake_embedder_is_deterministic_and_sized(fake_embedder):
    a, b = fake_embedder.embed(["token refresh logic", "token refresh logic"])
    assert a == b
    assert len(a) == EMBEDDING_DIM


def test_fake_embedder_ranks_shared_words_higher(fake_embedder):
    query, near, far = fake_embedder.embed(
        ["otp code generator", "generates otp code values", "renders the settings screen"]
    )
    dot = lambda x, y: sum(p * q for p, q in zip(x, y))
    assert dot(query, near) > dot(query, far)
