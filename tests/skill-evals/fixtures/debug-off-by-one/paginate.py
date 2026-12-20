def paginate(items, page, size):
    start = (page - 1) * size
    end = start + size - 1
    return items[start:end]
