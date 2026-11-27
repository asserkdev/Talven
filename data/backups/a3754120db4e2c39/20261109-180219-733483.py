#!/usr/bin/env python3
import pygame
import random

# Initialize pygame
pygame.init()

# Constants
SCREEN_WIDTH = 300
SCREEN_HEIGHT = 600
BLOCK_SIZE = 30
GRID_WIDTH = 10
GRID_HEIGHT = 20

# Colors
BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
RED = (255, 0, 0)
GREEN = (0, 255, 0)
BLUE = (0, 0, 255)
CYAN = (0, 255, 255)
MAGENTA = (255, 0, 255)
YELLOW = (255, 255, 0)
ORANGE = (255, 165, 0)

# Tetris shapes
SHAPES = [
    [[1, 1, 1, 1]],  # I
    [[1, 1, 1, 1]],  # O
    [[1, 1, 1, 1]],  # T
    [[1, 1, 1, 1]],  # S
    [[1, 1, 1, 1]],  # Z
    [[1, 1, 1, 1]],  # J
    [[1, 1, 1, 1]]   # L
]

# Colors for shapes
COLORS = [CYAN, YELLOW, MAGENTA, GREEN, RED, BLUE, ORANGE]

# Game setup
screen = pygame.display.set_mode((SCREEN_WIDTH, SCREEN_HEIGHT))
pygame.display.set_caption("Tetris")
clock = pygame.time.Clock()

# Create the grid
grid = [[0 for _ in range(GRID_WIDTH)] for _ in range(GRID_HEIGHT)]

# Current piece
current_piece = None
next_piece = None

# Game state
game_over = False
score = 0

def create_piece():
    shape = random.choice(SHAPES)
    color = random.choice(COLORS)
    return {
        'shape': shape,
        'color': color,
        'x': GRID_WIDTH // 2 - len(shape[0]) // 2,
        'y': 0
    }

def draw_grid():
    screen.fill(BLACK)
    for y in range(GRID_HEIGHT):
        for x in range(GRID_WIDTH):
            if grid[y][x]:
                pygame.draw.rect(screen, grid[y][x], (x * BLOCK_SIZE, y * BLOCK_SIZE, BLOCK_SIZE, BLOCK_SIZE))
    if current_piece:
        for y, row in enumerate(current_piece['shape']):
            for x, cell in enumerate(row):
                if cell:
                    pygame.draw.rect(screen, current_piece['color'],
                                     ((current_piece['x'] + x) * BLOCK_SIZE,
                                      (current_piece['y'] + y) * BLOCK_SIZE,
                                      BLOCK_SIZE, BLOCK_SIZE))

def move_piece(dx, dy):
    global current_piece
    new_x = current_piece['x'] + dx
    new_y = current_piece['y'] + dy
    if new_x < 0 or new_x + len(current_piece['shape'][0]) > GRID_WIDTH:
        return False
    if new_y < 0:
        return False
    if new_y + len(current_piece['shape']) > GRID_HEIGHT:
        return False
    for y, row in enumerate(current_piece['shape']):
        for x, cell in enumerate(row):
            if cell: